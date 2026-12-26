"""ADR 253: the OCR pool, sized to the machine it runs on.

Each OCR pool thread owns an EasyOCR reader, and torch runs a reader's work on a
team of threads that belongs to the calling thread, by default one thread for each
physical core. The battle pass reads eight crops at once, so eight teams, each as
large as the whole machine, ran together. `size_pool` gives each reader two threads
instead, or one on a machine too small for that. Every thread that builds a reader
applies the count (`limit_torch_threads`), because torch keeps it per thread.

The end-of-round PERFORMANCE read is the exception (`whole_machine`): it runs on
torch's own count, as every reader did before ADR 253. No battle pass runs on the end
screen, and on two threads a reader Impulse's read outran ADR 208's wait for its
frames (Anomaly 030).

No machine's figures are written here or in the shipped config: the repository is
public, and the count comes from the machine at start. The log and the machine
card (Design 023) record what each session used.
"""

from __future__ import annotations

import logging
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass

from .config_schema import schema_default

logger = logging.getLogger(__name__)

# The jobs the battle pass submits together: respawn, incoming, health, both ammo
# counts, fuel, telemetry and the weapon name (GameStateAnalyzer._run_ocr_in_background).
PASS_JOBS = 8

# The most threads a reader uses well. On VEDA two threads a reader read the pass fastest
# with every core free and with most of them busy, and four were slower than two (ADR 253).
USEFUL_THREADS = 2


@dataclass(frozen=True)
class PoolSize:
    """The pool's workers, each reader's torch threads, and the CPUs they were sized for."""

    workers: int
    torch_threads: int
    cpus: int


def usable_cpus() -> int:
    """The CPUs this process may run on: its affinity mask, where the OS has one."""
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def size_pool(cfg: "dict | None", cpus: "int | None" = None) -> PoolSize:
    """The pool for this machine. With `ocr_pool.torch_threads: 0`, each reader gets
    USEFUL_THREADS when the CPUs left after `reserve_cpus` can run all the pass's jobs
    at once, and one thread when they cannot. A positive value is used as given."""
    section = (cfg or {}).get("ocr_pool") or {}

    def get(key: str) -> int:
        return int(section.get(key, schema_default(f"ocr_pool.{key}")))

    cpus = usable_cpus() if cpus is None else cpus
    threads = get("torch_threads")
    if threads == 0:
        threads = USEFUL_THREADS if cpus - get("reserve_cpus") >= PASS_JOBS else 1
    return PoolSize(workers=get("workers"), torch_threads=threads, cpus=cpus)


# What configure() last decided, for the threads that build readers.
active: "PoolSize | None" = None

# torch's own count, read in configure() before any thread limits its own: what each
# reader ran on before ADR 253. None without torch.
machine_threads: "int | None" = None


def configure(cfg: "dict | None", *, gpu: bool) -> PoolSize:
    """Size the pool for this process, and say so once in the log."""
    global active, machine_threads
    active = size_pool(cfg)
    torch = sys.modules.get("torch")
    machine_threads = None if torch is None else torch.get_num_threads()
    logger.info("OCR mode: %s, a pool of %d workers with %d torch threads each (%d CPUs)",
                "GPU" if gpu else "CPU", active.workers, active.torch_threads, active.cpus)
    return active


def limit_torch_threads() -> None:
    """Run the calling thread's torch work on the configured number of threads.

    torch keeps the count per thread (it is an OpenMP setting), so every thread
    that builds a reader calls this first. It does nothing before configure(), or
    before EasyOCR has loaded torch: this module never imports torch itself.
    """
    torch = sys.modules.get("torch")
    if active is not None and torch is not None:
        torch.set_num_threads(active.torch_threads)


@contextmanager
def whole_machine():
    """Run the calling thread's torch work on torch's own count for the block, then on
    the configured count again. For OCR made while no battle pass runs: the end-of-round
    PERFORMANCE read (Anomaly 030). Does nothing before configure(), without torch, or
    when torch's own count is no larger than the configured one."""
    torch = sys.modules.get("torch")
    if (active is None or torch is None or machine_threads is None
            or machine_threads <= active.torch_threads):
        yield
        return
    torch.set_num_threads(machine_threads)
    try:
        yield
    finally:
        torch.set_num_threads(active.torch_threads)


def new_reader(easyocr, *, gpu: bool):
    """An English EasyOCR reader for the calling thread, which keeps it: the thread's
    torch work is limited first. `easyocr` is the module the analyzer imported."""
    limit_torch_threads()
    return easyocr.Reader(["en"], gpu=gpu, verbose=False)
