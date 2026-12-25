import pytest
import sys
import os
import warnings
import select
import shutil
import subprocess
import time
from pathlib import Path
import base64

# Third-party warnings (CR-021-07). pyproject.toml's filterwarnings covers a
# warning raised inside a test. These process-wide filters cover the rest: an
# OCR pool thread that finishes after its test, or an import at collection.
# PYTHONWARNINGS carries the pin_memory one into subprocesses (analyzer_cli.py).
# Until 2026-12-10 the raw strings here doubled their backslashes, so the torch
# patterns matched nothing, and the PYTHONWARNINGS message ended in ".*", which
# Python escapes and so matched nothing either.
_TORCH_QUANTIZATION = r"torch\.ao\.quantization is deprecated and will be removed in 2\.10\."
for _module in (r"easyocr\.detection", r"easyocr\.recognition",
                r"torch\.ao\.quantization\.quantize"):
    warnings.filterwarnings("ignore", message=_TORCH_QUANTIZATION,
                            category=DeprecationWarning, module=_module)
_PIN_MEMORY = "'pin_memory' argument is set as true but no accelerator is found"
warnings.filterwarnings("ignore", message=_PIN_MEMORY, category=UserWarning)

# The message field of PYTHONWARNINGS is a literal prefix, not a regex.
_pin_memory_filter = f"ignore:{_PIN_MEMORY}:UserWarning"
existing_warning_filters = os.environ.get("PYTHONWARNINGS", "")
if _pin_memory_filter not in existing_warning_filters:
    os.environ["PYTHONWARNINGS"] = (
        f"{existing_warning_filters},{_pin_memory_filter}" if existing_warning_filters else _pin_memory_filter
    )

# Import WINGMAN_VERSION from main module
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
try:
    from wingman.main import WINGMAN_VERSION
except Exception:
    WINGMAN_VERSION = "unknown"

# The Xvfb this pytest process started, if any (_start_private_display).
_private_display = None


def _start_xvfb(num):
    """Start Xvfb on :num; return (proc, number), or (None, None) if it exited.

    Xvfb exits at once when another server took :num after the caller's check.
    """
    read_fd, write_fd = os.pipe()
    # Same screen as scripts/gate-display.sh; keep them in step.
    proc = subprocess.Popen(
        ["Xvfb", f":{num}", "-displayfd", str(write_fd), "-nolisten", "tcp",
         "-screen", "0", "1920x1200x24"],
        pass_fds=(write_fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(write_fd)
    # Xvfb writes its display number to the fd once it accepts connections.
    number = b""
    deadline = time.monotonic() + 10.0
    with os.fdopen(read_fd, "rb", buffering=0) as pipe:
        while not number.endswith(b"\n"):
            ready, _, _ = select.select([pipe], [], [], max(deadline - time.monotonic(), 0))
            chunk = pipe.read(16) if ready else b""
            if not chunk:
                if ready:  # EOF: Xvfb exited, the number was taken
                    try:
                        proc.wait(timeout=2.0)
                        return None, None
                    except subprocess.TimeoutExpired:
                        pass
                proc.kill()
                proc.wait()
                raise pytest.UsageError("Xvfb did not start within 10s (ADR 153)")
            number += chunk
    return proc, number.decode().strip()


def _start_private_display():
    """Run the suite on a private Xvfb, as `make test` does (ADR 153).

    GNOME 50 raises an "Allow remote interaction" dialog for every XTest client
    on the session display, and pytest_sessionfinish sends XTest key releases.
    `make test` sources scripts/gate-display.sh first; a direct
    `uv run --active pytest tests/test_x.py` used to stay on :0 and prompt.
    No-op off Linux, without Xvfb, and when WINGMAN_GATE_DISPLAY is already set
    (make test, a gate lane, or WINGMAN_GATE_DISPLAY=real).
    """
    global _private_display
    if (os.environ.get("WINGMAN_GATE_DISPLAY") or not sys.platform.startswith("linux")
            or shutil.which("Xvfb") is None):
        return
    # Numbers from 100 up, as in scripts/gate-display.sh: a bare -displayfd
    # takes the lowest free number, which was the nested lane's :3 (ADR 099)
    # whenever its Xwayland was down, and `make r` then refused to start.
    for num in range(100, 200):
        if (os.path.exists(f"/tmp/.X11-unix/X{num}")
                or os.path.exists(f"/tmp/.X{num}-lock")):
            continue
        proc, number = _start_xvfb(num)
        if proc is not None:
            break
    else:
        raise pytest.UsageError("no free X display between :100 and :199 for Xvfb (ADR 153)")
    _private_display = proc
    display = f":{number}"
    # XDG_SESSION_TYPE=x11 so Capture picks mss rather than the PipeWire portal.
    os.environ.update(WINGMAN_GATE_DISPLAY=display, DISPLAY=display, XDG_SESSION_TYPE="x11")
    os.environ.pop("WAYLAND_DISPLAY", None)


def pytest_configure(config):
    _start_private_display()
    # Add WINGMAN_VERSION to the pytest-html report metadata
    if hasattr(config, '_metadata'):
        config._metadata['Wingman Version'] = WINGMAN_VERSION


def pytest_report_header(config):
    if _private_display is not None:
        return f"display: private Xvfb on {os.environ['DISPLAY']} (ADR 153)"
    return None


def pytest_unconfigure(config):
    if _private_display is not None:
        _private_display.terminate()
        try:
            _private_display.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _private_display.kill()

@pytest.fixture(autouse=True)
def _fresh_actuator_leases():
    """CR-018-09 Phase 2: the module-level Actuator records who holds which key,
    and for the throttle that record decides whether a release lifts the key. A
    lease left by one test must not keep the next test's throttle down.

    ADR 224: nor may the press veto a Controller built by one test installed,
    which would refuse the next test's presses whenever that controller's
    analyzer sat in GAME_BATTLE_MANUAL."""
    from wingman import controller as _controller
    _controller._actuator._held.clear()
    _controller._actuator._refusals.clear()
    _controller._actuator.set_press_veto(None)
    yield
    _controller._actuator._held.clear()
    _controller._actuator._refusals.clear()
    _controller._actuator.set_press_veto(None)


@pytest.fixture(autouse=True)
def _nobody_holds_the_lobby():
    """SAF-001.5: register_hotkeys() tells input_linux, for the whole process, whom to ask
    whether lobby manual is on. A controller one test left holding must not keep the next
    test's hotkeys from being delivered."""
    from wingman import input_linux
    input_linux.set_lobby_manual(None)
    input_linux._text_typed_ts.clear()


@pytest.fixture(autouse=True)
def _fresh_capture_budget():
    """CR-021-02: capture_budget keeps its free-space floor and folder budgets
    in module globals, and configure() keeps the current floor when a config
    omits min_free_gb. test_capture_budget.py sets a 10 GB floor, the shipped
    config's value, and its own reset kept it. Every later capture test then had
    its writes refused whenever /tmp held under 10 GB: 24 to 46 failures in full
    runs on 2026-12-09, none when a file ran alone. Each test starts from the
    module defaults (1 GB), which exist for exactly this."""
    from wingman import capture_budget as budget
    saved = (budget._min_free_bytes, budget._default_budget, dict(budget._dir_budgets),
             set(budget._floor_warned), set(budget._pruned_dirs))
    yield
    budget._min_free_bytes, budget._default_budget = saved[0], saved[1]
    for live, kept in zip((budget._dir_budgets, budget._floor_warned, budget._pruned_dirs),
                          saved[2:], strict=True):
        live.clear()
        live.update(kept)


@pytest.fixture(autouse=True)
def _no_ocr_model_outside_slow_tests(request, monkeypatch):
    """CR-021-01/-08: only a test marked `slow` loads an EasyOCR model.

    Every reader comes from wingman.analyzer._get_thread_ocr_reader, which loads
    about 300 MB of weights per thread. The analyzer's pool pre-warms 13 of them,
    one at a time, the first time anything touches it, so tests that never read
    text paid for that: the lifecycle tests took 20 to 25 s each, and a test whose
    fixture ended in cleanup() waited out the pre-warm (15 to 17 s for one-line
    tests). Outside `slow` tests the function hands back the reader a test put on
    its thread, or None, which is the path production takes when EasyOCR fails to
    start. A test that needs real OCR then fails, rather than passing slowly or
    passing because nothing was read: mark it `slow`.

    easyocr.Reader itself raises, for whatever goes round that function: a test
    that builds a Reader, or one that imported _get_thread_ocr_reader by name
    before this patch (its init catches the error and returns None).

    Only once the modules are imported, which every test file that builds an
    analyzer has done at collection. Importing them here would load torch for
    test files that never need it."""
    if request.node.get_closest_marker("slow"):
        return
    analyzer = sys.modules.get("wingman.analyzer")
    if analyzer is not None:
        monkeypatch.setattr(analyzer, "_get_thread_ocr_reader",
                            lambda: getattr(analyzer._thread_local, "reader", None))
    easyocr = sys.modules.get("easyocr")
    if easyocr is not None:
        monkeypatch.setattr(easyocr, "Reader", _no_model_outside_slow_tests)


def _no_model_outside_slow_tests(*_args, **_kwargs):
    raise RuntimeError("this test loads an EasyOCR model, so mark it "
                       "@pytest.mark.slow (tests/conftest.py, CR-021-01)")


def _release_all_injectable_keys():
    """Safety net: unstick any XTest key a test may have left held.

    XTest key state lives in the X SERVER and survives this process — a test
    that presses a real key and dies before releasing leaves the server
    auto-repeating it into whatever window is focused ('iiiii…', observed
    2026-08-14 after a make test run). The leak vector: tests neutralize
    wingman.controller.keyboard_module via monkeypatch, but monkeypatch
    reverts at TEST teardown while mission daemon threads keep running — a
    thread that reaches a key press after the revert presses the REAL key,
    and pytest exiting mid-hold (or mid-release: X round-trips take seconds
    under load) latches it. Releasing an un-pressed key is a no-op, so this
    releases everything injectable, unconditionally, at session end.
    """
    try:
        from wingman.controller import _ensure_xauthority, _XKEY_ALIASES
        _ensure_xauthority()
        from Xlib import display as _xdisplay, XK as _XK
        from Xlib.ext import xtest as _xtest
        import Xlib.X as _X
        d = _xdisplay.Display()
        try:
            for key in ("i", "j", "k", "l", "e", "d", "w", "space", "a", "f",
                        "p", "q", ";", "u", "y", "x", "g",
                        "up", "down", "left", "right"):
                name = _XKEY_ALIASES.get(key, key)
                ks = _XK.string_to_keysym(name)
                kc = d.keysym_to_keycode(ks) if ks else 0
                if kc:
                    _xtest.fake_input(d, _X.KeyRelease, kc)
            d.sync()
        finally:
            d.close()
    except Exception:
        pass  # headless CI / no X — nothing to unstick


def pytest_sessionfinish(session, exitstatus):
    """Release any injected key a test left held."""
    _release_all_injectable_keys()


@pytest.hookimpl(optionalhook=True)
def pytest_html_results_summary(prefix, summary, postfix):
    prefix.extend([f"Wingman Version: {WINGMAN_VERSION}"])

    # Add debug OCR images to the summary section
    test_output_dir = Path(__file__).parent / "test-output"
    debug_images = [
        ("debug_ocr_grayscale.png", "OCR Grayscale Conversion"),
        ("debug_ocr_binary.png", "OCR Binary Thresholding"),
        ("debug_ocr_downscaled.png", "OCR Downscaled for Recognition"),
    ]

    # Check if any debug images exist
    images_html = ""
    for filename, label in debug_images:
        image_path = test_output_dir / filename
        if image_path.exists():
            try:
                # Read image and encode as base64
                with open(image_path, 'rb') as f:
                    img_data = base64.b64encode(f.read()).decode('utf-8')
                images_html += f'<div style="margin: 20px 0;"><h4>{label}</h4><img src="data:image/png;base64,{img_data}" style="max-width: 600px; border: 1px solid #ddd;"></div>'
            except Exception:
                pass

    if images_html:
        # Add images section to postfix (bottom of summary)
        postfix.extend([
            '<h3 style="margin-top: 30px;">OCR Debug Images</h3>',
            images_html
        ])
