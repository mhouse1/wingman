"""Design 018 Phase 2: the score ingest wingman runs before the ADR 202 wait.

`make r` runs `scripts/round-scores.py after-session` once wingman exits. When
the session cycle ends a session, that exit comes only after the 120 s wait, so
a crash, kill or closed terminal during the wait left the session's rounds out
of the dashboard until the next ingest. Wingman now runs the ingest itself,
after the game closes and before the wait, and `make r` skips its own run on
exit 75.

Its own module because `wingman.main` must not import subprocess
(tests/test_main_game_end.py: main once used it to power off the host).
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "round-scores.py"
# A real after-session ingest took about 8 s on VEDA (2026-12-12); the bound is
# for a hung Docker, not a slow read.
TIMEOUT_S = 120.0


def ingest_scores(logger) -> bool:
    """Load the session's rounds into the score dashboard. The script's own
    gates apply (VEDA, the dashboard switched on, the stack up); anywhere else
    it does nothing.

    The script runs in its own session, so a Ctrl-C at the terminal does not
    cut the load short; this waits for it, up to the timeout. True when a
    Ctrl-C arrived meanwhile, which the caller takes as a stop. Never raises.
    """
    try:
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), "after-session"],
            cwd=SCRIPT.parent.parent, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            start_new_session=True)
    except OSError as exc:
        logger.warning("SESSION CYCLE: score ingest did not start: %s", exc)
        return False
    interrupted = False
    deadline = time.monotonic() + TIMEOUT_S
    while True:
        try:
            out, _ = proc.communicate(timeout=max(0.0, deadline - time.monotonic()))
            break
        except KeyboardInterrupt:
            interrupted = True
        except subprocess.TimeoutExpired:
            # Its own session, so its group is the ingest and the docker
            # compose exec it may be stuck in.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (AttributeError, OSError):    # no process groups on Windows
                proc.kill()
            proc.communicate()
            logger.warning("SESSION CYCLE: score ingest still running after %.0f s — "
                           "killed; the next ingest loads this session", TIMEOUT_S)
            return interrupted
    for line in (out or "").splitlines():
        logger.info("SESSION CYCLE: %s", line)
    return interrupted
