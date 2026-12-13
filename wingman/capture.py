import contextlib
import glob
import logging
import os
import re
import subprocess
import sys
import threading
import time

import numpy as np
from mss import mss

from .suppressed import log_suppressed

logger = logging.getLogger(__name__)


class _MssBackend:
    """Screen capture via mss — Windows and Linux X11."""

    def __init__(self, region, monitor_index=1, game_window_offset=None, display=None):
        self.region = region
        self.monitor_index = monitor_index
        # ADR 099: grab from an explicit display rather than DISPLAY. The env var
        # stays pointed at the operator's screen so the XRecord hotkey listener
        # still sees their keys; only capture and injection move.
        self._display = display
        # Linux click paths resolve absolute coords via Capture.game_screen_offset,
        # which only ever consulted the PipeWire backend — so on an X11 session
        # every click failed with "offset not known yet". For mss the answer is
        # not a guess: frames come from get_monitor_rect(), so that rect's origin
        # IS the offset. An explicit config value still wins.
        self._configured_offset = game_window_offset
        self._sct = mss(display=display) if display else mss()
        self._grabber = None            # Future 020 item 5, `nested.shared_grab`
        self.connections_opened = 0     # by grab_from_thread's own fallback

    @property
    def _game_offset(self):
        """Origin of the captured rect in absolute screen coords."""
        rect = self.get_monitor_rect()
        return (rect["left"], rect["top"])

    def get_monitor_rect(self):
        monitors = self._sct.monitors
        if self.monitor_index < 1 or self.monitor_index >= len(monitors):
            raise ValueError(
                f"Monitor index {self.monitor_index} out of range. "
                f"Found {len(monitors) - 1} monitors."
            )
        mon = monitors[self.monitor_index]
        return {
            "left": mon["left"] + self.region[0],
            "top": mon["top"] + self.region[1],
            "width": self.region[2],
            "height": self.region[3],
        }

    def get_frame(self):
        try:
            s = self._sct.grab(self.get_monitor_rect())
            return np.array(s)[:, :, :3]
        except Exception:
            return None

    def grab_from_thread(self):
        """A frame for a thread other than the constructing one.

        With a shared grabber (Future 020 item 5) the grab is made on its thread,
        over its one X connection. Without one, or when it cannot answer, a fresh
        mss context is opened for this call (mss keeps its display per thread).
        """
        grabber = getattr(self, "_grabber", None)
        if grabber is not None:
            frame = grabber.grab()
            if frame is not _SharedGrabber.UNAVAILABLE:
                return frame
        self.connections_opened = getattr(self, "connections_opened", 0) + 1
        try:
            with (mss(display=self._display) if self._display else mss()) as sct:
                return np.array(sct.grab(self.get_monitor_rect()))[:, :, :3]
        except Exception:
            return None

    def start_shared_grabber(self) -> None:
        """Serve `grab_from_thread` from one thread with one X connection."""
        if getattr(self, "_grabber", None) is None:
            self._grabber = _SharedGrabber(self._display, self.get_monitor_rect)
            self._grabber.start()

    def cleanup(self):
        grabber = getattr(self, "_grabber", None)
        if grabber is not None:
            grabber.stop()
            self._grabber = None


class _SharedGrabber:
    """One thread, one mss context, grabs on request (Future 020 item 5).

    `grab_from_thread` used to open and close an X connection on every call,
    about six a second from the pursuit alone: the pattern ADR 091 removed from
    key injection. mss already serialises every grab in the process behind one
    lock, so serving them from one thread costs no parallelism. Each request
    gets its own grab, made when it arrives, so a caller's frame is as fresh as
    before. A request the grabber cannot answer within `timeout_s` (it died, or
    is stuck) returns UNAVAILABLE and the caller falls back to its own grab.
    """

    UNAVAILABLE = object()

    def __init__(self, display, monitor_rect, *, timeout_s: float = 1.0, mss_factory=None):
        import queue
        self._display = display
        self._monitor_rect = monitor_rect
        self._timeout_s = float(timeout_s)
        self._mss_factory = mss_factory or (lambda: mss(display=display) if display else mss())
        self._requests: "queue.Queue" = queue.Queue()
        self._stop = threading.Event()
        self._thread = None
        self.connections_opened = 0
        self._warned = False

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="shared-grabber", daemon=True)
        self._thread.start()

    def stop(self, join_s: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=join_s)

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def grab(self):
        if not self.alive():
            return self.UNAVAILABLE
        done = threading.Event()
        slot = [self.UNAVAILABLE]
        self._requests.put((done, slot))
        if not done.wait(timeout=self._timeout_s):
            if not self._warned:
                self._warned = True
                logger.warning("Capture: the shared grabber did not answer within %.1f s; "
                               "grabbing on the caller's own connection", self._timeout_s)
            return self.UNAVAILABLE
        return slot[0]

    def _run(self) -> None:
        import queue
        sct = None
        try:
            while not self._stop.is_set():
                try:
                    done, slot = self._requests.get(timeout=0.5)
                except queue.Empty:
                    continue
                try:
                    if sct is None:
                        sct = self._mss_factory()
                        self.connections_opened += 1
                    slot[0] = np.array(sct.grab(self._monitor_rect()))[:, :, :3]
                except Exception:
                    slot[0] = None
                    # A failed grab may be a lost connection: open a new one next time.
                    if sct is not None:
                        with contextlib.suppress(Exception):
                            sct.close()
                    sct = None
                finally:
                    done.set()
        finally:
            if sct is not None:
                with contextlib.suppress(Exception):
                    sct.close()
            # Anyone still waiting gets UNAVAILABLE at once rather than at the timeout.
            while True:
                try:
                    done, _slot = self._requests.get_nowait()
                except queue.Empty:
                    break
                done.set()


class GrabInfo:
    """What one thread's last `grab_from_thread` returned (Future 020 item 5)."""

    __slots__ = ("seq", "grabbed_at", "repeat", "gap_s")

    def __init__(self, seq: int, grabbed_at: float, repeat: bool, gap_s: "float | None"):
        self.seq = seq                  # process-wide count of thread grabs
        self.grabbed_at = grabbed_at    # monotonic, when the grab returned
        self.repeat = repeat            # same picture as the grab before it, by any thread
        self.gap_s = gap_s              # seconds since that grab


class GrabCensus:
    """Counts thread grabs and the pictures that repeat (Future 020 item 5).

    A repeat is a grab whose picture matches the previous thread grab's on a
    strided probe (`PictureClock`'s test). One that comes more than
    `stale_gap_s` after the grab before means the game presented no new frame in
    that time; a repeat closer than that is two grabs inside one game frame. The
    census logs one CAPTURE line every `log_every_s`, so "a quarter of pursuit
    grabs repeat the previous picture" can be split into the two causes.
    """

    def __init__(self, *, step: int = 32, stale_gap_s: float = 0.05,
                 log_every_s: float = 600.0, clock=time.monotonic):
        self._step = max(1, int(step))
        self._stale_gap_s = float(stale_gap_s)
        self._log_every_s = float(log_every_s)
        self._clock = clock
        self._lock = threading.Lock()
        self._probe = None
        self._last_at = None
        self._local = threading.local()
        self.seq = 0
        self._window = {"grabs": 0, "failed": 0, "repeats": 0, "stale": 0}
        self._window_started = clock()

    def note(self, frame) -> GrabInfo:
        now = self._clock()
        probe = (np.ascontiguousarray(frame[::self._step, ::self._step])
                 if isinstance(frame, np.ndarray) else None)
        line = None
        with self._lock:
            self.seq += 1
            gap = None if self._last_at is None else now - self._last_at
            repeat = (probe is not None and self._probe is not None
                      and probe.shape == self._probe.shape
                      and np.array_equal(probe, self._probe))
            w = self._window
            w["grabs"] += 1
            if probe is None:
                w["failed"] += 1
            else:
                self._probe = probe
                self._last_at = now
            if repeat:
                w["repeats"] += 1
                if gap is not None and gap > self._stale_gap_s:
                    w["stale"] += 1
            info = GrabInfo(self.seq, now, bool(repeat), gap)
            if now - self._window_started >= self._log_every_s:
                line = dict(w)
                span = now - self._window_started
                self._window = {"grabs": 0, "failed": 0, "repeats": 0, "stale": 0}
                self._window_started = now
        self._local.info = info
        if line is not None:
            n = max(1, line["grabs"])
            logger.info("CAPTURE: %.0f s: %d thread grabs, %d failed, %d (%.0f%%) repeat the "
                        "grab before, %d of them more than %.0f ms after it (Future 020)",
                        span, line["grabs"], line["failed"], line["repeats"],
                        100.0 * line["repeats"] / n, line["stale"], 1000 * self._stale_gap_s)
        return info

    def last(self) -> "GrabInfo | None":
        """This thread's last grab, or None before its first."""
        return getattr(self._local, "info", None)


class _PipeWireBackend:
    """Screen capture via PipeWire XDG Desktop Portal — GNOME Wayland.

    Captures the full monitor (types=1). On first use shows the GNOME Share Screen
    dialog; subsequent starts use a saved restore token and skip the dialog.

    Because DXVK/Wine renders as a Wayland surface with no X11 presence, the game
    window position is detected visually: on the first frame whose dimensions differ
    from the configured game size, we scan for where non-desktop-background content
    starts and cache that offset. Crop regions in the analyzer use fractional coords
    so they work at any game resolution.

    The portal session (and PipeWire node) stays alive as long as this object is alive.
    """

    # Re-check window position if this many consecutive frames had mismatched size
    _REDETECT_AFTER = 30

    def __init__(self, region, game_window_offset=None):
        self.region = region          # (left, top, game_width, game_height) from config
        self.monitor_index = 1
        self._bus = None              # keeps portal session alive
        self._pipeline = None
        self._appsink = None
        # Explicit offset from config (x, y); None means attempt visual detection
        self._configured_offset = game_window_offset
        self._game_offset = game_window_offset
        self._miss_count = 0
        self._detecting = False       # True while background detect thread is running
        self._detection_warned = False  # True after first "game not found" warning
        self._last_frame = None
        self._last_frame_lock = threading.Lock()
        self._setup()

    def _setup(self):
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        if not Gst.is_initialized():
            Gst.init(None)

        from wingman.portal import acquire_screencast_node
        node_id, self._bus = acquire_screencast_node()
        logger.info("PipeWireBackend: node_id=%d, starting pipeline", node_id)

        pipeline_str = (
            f"pipewiresrc path={node_id} keepalive-time=5000 "
            f"! videoconvert "
            f"! video/x-raw,format=BGR "
            f"! appsink name=sink max-buffers=2 drop=true sync=false"
        )
        self._pipeline = Gst.parse_launch(pipeline_str)
        self._appsink = self._pipeline.get_by_name("sink")
        ret = self._pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("PipeWireBackend: GStreamer pipeline failed to start")
        logger.info("PipeWireBackend: pipeline running")

    def _looks_like_game(self, frame, ox, oy):
        """Return True if the crop at (ox,oy)+game_size looks like MetalStorm.

        MetalStorm has a dark HUD bar occupying the bottom ~12% of the frame
        (mean brightness < 35) and a very dark top-right radar/status region.
        Browser videos and VS Code don't satisfy both conditions simultaneously.
        """
        _, _, gw, gh = self.region
        fh, fw = frame.shape[:2]
        if ox + gw > fw or oy + gh > fh:
            return False

        # Bottom HUD bar (health/ammo strip)
        hud_y1 = oy + int(gh * 0.88)
        hud_y2 = oy + int(gh * 0.97)
        hud = frame[hud_y1:hud_y2, ox:ox + gw]
        if hud.size == 0:
            return False
        hud_brightness = float(np.mean(hud))

        # Top-right corner (radar / good-luck text area) — always dark in MetalStorm
        tr_x1 = ox + int(gw * 0.85)
        tr_y1 = oy
        tr_y2 = oy + int(gh * 0.08)
        tr = frame[tr_y1:tr_y2, tr_x1:ox + gw]
        if tr.size == 0:
            return False
        tr_brightness = float(np.mean(tr))

        ok = hud_brightness < 45 and tr_brightness < 45
        logger.info(
            "PipeWireBackend: HUD check at (%d,%d): bottom=%.1f top-right=%.1f → %s",
            ox, oy, hud_brightness, tr_brightness, "GAME" if ok else "not-game",
        )
        return ok

    def _detect_via_x11(self):
        """Find the game window position via xwininfo (Wine Desktop / game title).

        Wine/Proton games create XWayland windows even when DXVK renders as a
        Wayland surface. The outer Wine window-management layer registers an X11
        window titled 'Metalstorm' or 'Wine Desktop' that xwininfo can locate.

        Returns (ox, oy) absolute top-left in monitor coordinates, or None.
        """
        try:
            result = subprocess.run(
                ["xwininfo", "-root", "-tree"],
                capture_output=True, text=True, timeout=5.0,
            )
        except Exception as e:
            logger.debug("PipeWireBackend: xwininfo unavailable: %s", e)
            return None

        _, _, gw, gh = self.region
        geom_re = re.compile(r'(\d+)x(\d+)\+\d+\+\d+\s+\+(\d+)\+(\d+)')

        # Prefer the exact game title, then Wine Desktop with matching game class.
        candidates = []
        for line in result.stdout.splitlines():
            if '"Metalstorm"' in line:
                priority = 0
            elif '"Wine Desktop"' in line and "steam_app_0" in line:
                priority = 1
            else:
                continue
            m = geom_re.search(line)
            if not m:
                continue
            w, h = int(m.group(1)), int(m.group(2))
            ox, oy = int(m.group(3)), int(m.group(4))
            if w == gw and h == gh:
                candidates.append((priority, ox, oy, line.strip()))

        if not candidates:
            logger.debug(
                "PipeWireBackend: xwininfo: no '%dx%d' window titled Metalstorm "
                "or Wine Desktop found (game may not be running yet)",
                gw, gh,
            )
            return None

        candidates.sort()
        _, ox, oy, matched_line = candidates[0]
        logger.info(
            "PipeWireBackend: game window found via xwininfo at (%d, %d) — %s",
            ox, oy, matched_line,
        )
        return (ox, oy)

    def _detect_game_offset(self, frame1):
        """Detect game window position — X11 lookup first, frame-diff fallback.

        Primary: xwininfo finds the 'Metalstorm' / 'Wine Desktop' X11 window and
        returns its absolute monitor-frame coordinates directly. No motion needed,
        works on static loading screens, monitor-size agnostic.

        Fallback: frame differencing across multiple frame pairs finds the largest
        moving region and validates it against MetalStorm's dark HUD signature.

        Returns (ox, oy) top-left of the game in the monitor frame, or None.
        """
        _, _, gw, gh = self.region
        fh, fw = frame1.shape[:2]

        # --- Primary: X11 window lookup ---
        x11_offset = self._detect_via_x11()
        if x11_offset is not None:
            ox, oy = x11_offset
            if ox >= 0 and ox + gw <= fw and oy >= 0 and oy + gh <= fh:
                return x11_offset
            logger.warning(
                "PipeWireBackend: xwininfo position (%d,%d) out of bounds for %dx%d frame — "
                "falling back to frame-diff",
                ox, oy, fw, fh,
            )

        # --- Fallback: frame differencing + HUD verification ---
        import cv2
        accumulated = np.zeros((fh, fw), dtype=np.float32)
        prev = frame1
        for gap_ms in (200, 300, 500):
            time.sleep(gap_ms / 1000.0)
            curr = self._pull_raw_frame()
            if curr is None:
                continue
            diff = np.abs(curr.astype(np.int16) - prev.astype(np.int16)).max(axis=2).astype(np.float32)
            accumulated = np.maximum(accumulated, diff)
            prev = curr

        motion = (accumulated > 6).astype(np.uint8)
        kernel = np.ones((40, 40), np.uint8)
        dilated = cv2.dilate(motion, kernel)

        contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            logger.info(
                "PipeWireBackend: frame-diff: no motion blobs in %dx%d frame "
                "(game may be static/loading or fully occluded)",
                fw, fh,
            )
            return None

        min_area = gw * gh * 0.03
        large_blobs = [
            c for c in sorted(contours, key=cv2.contourArea, reverse=True)
            if cv2.contourArea(c) >= min_area
        ]
        logger.info(
            "PipeWireBackend: frame-diff: %d motion blob(s) above %.0f px²",
            len(large_blobs), min_area,
        )
        for contour in large_blobs:
            area = cv2.contourArea(contour)
            x, y, cw, ch = cv2.boundingRect(contour)
            cx = x + cw // 2
            cy = y + ch // 2
            ox = max(0, min(cx - gw // 2, fw - gw))
            oy = max(0, min(cy - gh // 2, fh - gh))
            if self._looks_like_game(prev, ox, oy):
                logger.info(
                    "PipeWireBackend: game detected via frame-diff at (%d, %d) in %dx%d monitor "
                    "(blob centre %d,%d area=%.0f)",
                    ox, oy, fw, fh, cx, cy, area,
                )
                return (ox, oy)
            logger.info(
                "PipeWireBackend: frame-diff blob at (%d,%d) %dx%d area=%.0f rejected by HUD check",
                x, y, cw, ch, area,
            )

        return None

    def get_monitor_rect(self):
        return None

    def _pull_raw_frame(self):
        from gi.repository import Gst
        sample = self._appsink.emit("try-pull-sample", 5 * Gst.SECOND)
        if sample is None:
            logger.warning("PipeWireBackend: no frame within 5 s — pipeline stalled?")
            return None
        buf = sample.get_buffer()
        caps = sample.get_caps()
        struct = caps.get_structure(0)
        w = struct.get_int("width")[1]
        h = struct.get_int("height")[1]
        ok, map_info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return None
        arr = np.frombuffer(map_info.data, dtype=np.uint8).reshape(h, w, 3).copy()
        buf.unmap(map_info)
        return arr

    def _detect_and_cache(self, arr):
        """Background thread: run full detection (X11 + frame-diff) and update _game_offset."""
        try:
            offset = self._detect_game_offset(arr)
            if offset is not None:
                self._game_offset = offset
                self._miss_count = 0
                self._detection_warned = False
                logger.info("PipeWireBackend: background detection found game at (%d, %d)", *offset)
        except Exception:
            logger.exception("PipeWireBackend: background detection error")
        finally:
            self._detecting = False

    def get_frame(self):
        if self._appsink is None:
            return None
        arr = self._pull_raw_frame()
        if arr is None:
            return None

        fh, fw = arr.shape[:2]
        _, _, gw, gh = self.region

        # Stream is already game-sized (e.g. window capture or same-res monitor)
        if fw == gw and fh == gh:
            with self._last_frame_lock:
                self._last_frame = arr
            return arr

        # Monitor frame: use configured offset if available
        if self._configured_offset is not None:
            ox, oy = self._configured_offset
        else:
            if self._game_offset is None:
                if self._detecting:
                    # Background frame-diff detection in progress; yield this tick.
                    return None

                # Fast path: X11 window lookup (no sleep, no subprocess output to parse).
                x11 = self._detect_via_x11()
                if x11 is not None:
                    ox11, oy11 = x11
                    if ox11 >= 0 and ox11 + gw <= fw and oy11 >= 0 and oy11 + gh <= fh:
                        self._game_offset = x11
                        self._miss_count = 0
                        self._detection_warned = False

                if self._game_offset is None:
                    # Log and save debug frame only on the first miss.
                    if not self._detection_warned:
                        self._detection_warned = True
                        logger.warning(
                            "PipeWireBackend: game window not found in %dx%d frame — "
                            "make sure MetalStorm is visible on screen (not minimised). "
                            "Saving debug frame to /tmp/wingman_detect_fail.png. "
                            "If this persists, run 'make find-game' and set "
                            "game_window_offset in config.yaml.",
                            fw, fh,
                        )
                        try:
                            import cv2 as _cv2
                            _half = _cv2.resize(arr, (fw // 2, fh // 2))
                            _cv2.imwrite("/tmp/wingman_detect_fail.png", _half)
                        except Exception as e:
                            logger.debug("Capture: could not write detect-fail debug image: %s", e)
                    self._miss_count += 1
                    # Start background frame-diff detection on first miss and every
                    # _REDETECT_AFTER non-detecting misses thereafter.
                    if self._miss_count % self._REDETECT_AFTER == 1:
                        self._detecting = True
                        threading.Thread(
                            target=self._detect_and_cache,
                            args=(arr,),
                            daemon=True,
                            name="PipeWire-detect",
                        ).start()
                    return None
            ox, oy = self._game_offset

        cropped = arr[oy:oy + gh, ox:ox + gw]
        if cropped.shape[:2] != (gh, gw):
            logger.warning(
                "PipeWireBackend: crop at (%d,%d)+%dx%d out of bounds for %dx%d frame",
                ox, oy, gw, gh, fw, fh,
            )
            self._game_offset = None
            self._miss_count = 0  # reset so detection runs promptly on next frame
            return None
        with self._last_frame_lock:
            self._last_frame = cropped
        return cropped

    def grab_from_thread(self):
        with self._last_frame_lock:
            return self._last_frame

    def cleanup(self):
        if self._pipeline:
            self._pipeline.set_state(
                __import__("gi.repository.Gst", fromlist=["Gst"]).State.NULL
            )


class _GstBackend:
    """Screen capture via GStreamer ximagesrc — Linux Wayland with XWayland Wine window.

    Uses gst-launch-1.0 ximagesrc (XShm-based) to capture the screen region occupied
    by the MetalStorm Wine virtual desktop window. xwd is not used because Mutter blocks
    X_GetImage on XWayland windows (BadMatch); XShm via ximagesrc bypasses this.

    Kept as a fallback but superseded by _PipeWireBackend on GNOME Wayland — DXVK games
    render as Wayland surfaces (not X11 windows), so ximagesrc captures only black frames.
    """

    def __init__(self, region):
        self.region = region          # (left, top, width, height) relative to game window
        self.monitor_index = 1        # kept for controller logging compat
        self._xauth = self._find_xauthority()
        self._win_pos = None          # cached (abs_x, abs_y) of game window on screen
        self._last_discovery_ts = 0.0 # throttle xwininfo when game is not running
        self._discovery_interval = 2.0

    def _find_xauthority(self):
        xauth = os.environ.get("XAUTHORITY", "")
        if xauth and os.path.exists(xauth):
            return xauth
        for path in glob.glob(f"/run/user/{os.getuid()}/.mutter-Xwaylandauth.*"):
            return path
        return None

    def _env(self):
        env = dict(os.environ)
        if self._xauth:
            env["XAUTHORITY"] = self._xauth
        return env

    def _find_game_window_position(self):
        """Return (abs_x, abs_y) of the Wine/Metalstorm window's top-left on screen."""
        try:
            tree = subprocess.run(
                ["xwininfo", "-root", "-tree"],
                capture_output=True, text=True, env=self._env(), timeout=5.0,
            )
        except Exception:
            return None

        w, h = self.region[2], self.region[3]
        geom_tag = f"{w}x{h}"
        wid = None
        skip_classes = {"code", "Code", "mutter-x11-frames", "ibus-x11", "gsd-xsettings"}
        for line in tree.stdout.splitlines():
            m = re.search(r'(0x[0-9a-fA-F]+)\s+"([^"]*)"(?:\s*:\s*\("([^"]*)"\s*"([^"]*)"\))?', line)
            if not m:
                continue
            line_wid, title = m.group(1), m.group(2)
            wm_class = m.group(3) or ""
            # skip known non-game windows
            if wm_class in skip_classes or "Visual Studio" in title:
                continue
            if title.lower() in ("metalstorm", "wine desktop", "metastorm"):
                logger.debug("GstBackend: found game window by title %r wid=%s", title, line_wid)
                wid = line_wid
                break
            if geom_tag in line and wid is None:
                logger.debug("GstBackend: found candidate by geometry %s wid=%s title=%r", geom_tag, line_wid, title)
                wid = line_wid

        if not wid:
            logger.debug("GstBackend: no game window found (xwininfo saw %d lines)", len(tree.stdout.splitlines()))
            return None

        try:
            stats = subprocess.run(
                ["xwininfo", "-id", wid, "-stats"],
                capture_output=True, text=True, env=self._env(), timeout=5.0,
            )
        except Exception:
            return None

        abs_x = abs_y = None
        for line in stats.stdout.splitlines():
            if "Absolute upper-left X:" in line:
                abs_x = int(line.split(":")[-1].strip())
            elif "Absolute upper-left Y:" in line:
                abs_y = int(line.split(":")[-1].strip())

        if abs_x is not None and abs_y is not None:
            return (abs_x, abs_y)
        return None

    def get_monitor_rect(self):
        # GStreamer backend captures by screen coordinates; no mss monitor rect.
        return None

    def get_frame(self):
        if self._win_pos is None:
            now = time.time()
            if now - self._last_discovery_ts >= self._discovery_interval:
                self._last_discovery_ts = now
                self._win_pos = self._find_game_window_position()
        if self._win_pos is None:
            return None

        win_x, win_y = self._win_pos
        rx, ry, rw, rh = self.region
        startx = win_x + rx
        starty = win_y + ry
        endx = startx + rw - 1
        endy = starty + rh - 1

        try:
            result = subprocess.run(
                [
                    "gst-launch-1.0", "-q",
                    "ximagesrc",
                    f"startx={startx}", f"starty={starty}",
                    f"endx={endx}", f"endy={endy}",
                    "num-buffers=1",
                    "!", "videoconvert",
                    "!", f"video/x-raw,format=BGR,width={rw},height={rh}",
                    "!", "fdsink", "fd=1",
                ],
                capture_output=True, env=self._env(), timeout=5.0,
            )
        except Exception:
            self._win_pos = None
            return None

        expected = rw * rh * 3
        if result.returncode != 0 or len(result.stdout) < expected:
            self._win_pos = None
            return None

        return np.frombuffer(result.stdout, dtype=np.uint8)[:expected].reshape(rh, rw, 3).copy()

    def grab_from_thread(self):
        """GStreamer subprocess is inherently thread-safe; delegates to get_frame()."""
        return self.get_frame()


def _is_wayland():
    return (
        sys.platform != "win32"
        and os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    )


class Capture:
    """Platform-dispatched screen capture.

    Linux Wayland: _PipeWireBackend (XDG Desktop Portal + GStreamer pipewiresrc).
      DXVK/Vulkan games render as Wayland surfaces and are invisible to X11 XShm;
      PipeWire is the only reliable capture path on GNOME Wayland.
    Windows / Linux X11: _MssBackend (mss + XGetImage).
    """

    # ADR 230: told of every grabbed picture, the main loop's and the threads';
    # replaced, never changed in place, by add_frame_observer.
    _frame_observers: tuple = ()

    def __init__(self, region, monitor_index=1, game_window_offset=None, display=None,
                 shared_grab: bool = False):
        self.region = region
        self.monitor_index = monitor_index
        self._last_frame_ts = None
        # Future 020 item 5: every thread grab is counted, and each thread can ask
        # what its last grab was (`last_grab`).
        self.grab_census = GrabCensus()
        # ADR 099: an explicit display means the nested lane, where the game is
        # an ordinary X client on a server we own. That is an X11 grab whatever
        # the host session type says, so it selects the backend outright rather
        # than consulting _is_wayland().
        if display:
            self._backend = _MssBackend(region, monitor_index,
                                        game_window_offset=game_window_offset,
                                        display=display)
        elif _is_wayland():
            self._backend = _PipeWireBackend(region, game_window_offset=game_window_offset)
        else:
            self._backend = _MssBackend(region, monitor_index,
                                        game_window_offset=game_window_offset)
        if shared_grab and hasattr(self._backend, "start_shared_grabber"):
            self._backend.start_shared_grabber()
            logger.info("Capture: thread grabs share one X connection (nested.shared_grab, "
                        "Future 020)")

    def get_monitor_rect(self):
        """Returns monitor rect dict for mss callers; None on Wayland/GStreamer backend."""
        return self._backend.get_monitor_rect()

    def get_frame(self):
        """Return a BGR frame. Call from the thread that constructed this Capture."""
        frame = self._backend.get_frame()
        if frame is not None:
            self._last_frame_ts = time.monotonic()
            if self._frame_observers:
                self._tell_observers(frame, self._last_frame_ts, None)
        return frame

    def seconds_since_last_frame(self):
        """Age of the most recent successful get_frame(), or None before the first.

        Thread-safe to read from daemon threads (single float assignment). Lets
        injection paths detect a stalled pipeline / lost display and stop
        pressing keys into whatever window is actually focused.
        """
        if self._last_frame_ts is None:
            return None
        return time.monotonic() - self._last_frame_ts

    def grab_from_thread(self):
        """Thread-safe frame grab for daemon threads. `last_grab()` then says,
        on the same thread, which grab it was and whether its picture repeats the
        grab before it."""
        frame = self._backend.grab_from_thread()
        info = self.grab_census.note(frame)
        if frame is not None and self._frame_observers:
            self._tell_observers(frame, info.grabbed_at, info.repeat)
        return frame

    def last_grab(self) -> "GrabInfo | None":
        """The calling thread's last `grab_from_thread` (Future 020 item 5)."""
        return self.grab_census.last()

    def add_frame_observer(self, fn) -> None:
        """ADR 230: call fn(frame, grabbed_at, repeat) on the grabbing thread after
        every grab that returned a picture. `grabbed_at` is monotonic seconds.
        `repeat` is the census's verdict for a thread grab and None for the main
        loop's. An observer must return at once and must not change the frame."""
        self._frame_observers = (*self._frame_observers, fn)

    def _tell_observers(self, frame, grabbed_at, repeat) -> None:
        for fn in self._frame_observers:
            try:
                fn(frame, grabbed_at, repeat)
            except Exception as exc:  # noqa: BLE001 - an observer never fails a grab
                log_suppressed(logger, "capture_frame_observer", exc)

    @property
    def game_screen_offset(self):
        """Top-left of the game window in absolute monitor coordinates, or None.

        On Wayland/PipeWire: returns the cached xwininfo/frame-diff position.
        On Windows/X11/mss: returns the monitor rect origin, which is where the
        frames actually came from. It used to return None here, which is what
        made every click on an X11 session fail with "offset not known yet".
        An explicitly configured offset wins over both.
        """
        b = self._backend
        if hasattr(b, "_configured_offset") and b._configured_offset is not None:
            return b._configured_offset
        if hasattr(b, "_game_offset") and b._game_offset is not None:
            return b._game_offset
        return None

    def cleanup(self):
        """Stop the backend (pipeline, threads) and release resources."""
        if hasattr(self._backend, "cleanup"):
            self._backend.cleanup()
