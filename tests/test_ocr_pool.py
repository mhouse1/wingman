"""ADR 253: the OCR pool is sized to the machine, and each reader's thread applies it.

torch keeps its thread count per thread, so the limit has to be set in every
thread that builds a reader, before the reader runs anything.
"""

import copy
import os
import sys
import threading
import types
from pathlib import Path

import pytest
import yaml

from constants import CONFIG_PATH
from wingman import ocr_pool


def test_a_reader_gets_two_threads_when_the_pass_fits_beside_the_reserve():
    def threads(cpus):
        return ocr_pool.size_pool({}, cpus=cpus).torch_threads
    assert threads(16) == 2      # 16 - 4 leaves room for the pass's 8 jobs
    assert threads(11) == 1      # 7 left: one thread each
    assert threads(4) == 1       # never below one
    assert threads(40) == 2      # never above the threads a reader uses well


def test_a_set_count_is_used_as_given_and_the_workers_follow_the_config():
    pool = ocr_pool.size_pool({"ocr_pool": {"workers": 6, "torch_threads": 3}}, cpus=8)
    assert pool == ocr_pool.PoolSize(workers=6, torch_threads=3, cpus=8)
    assert ocr_pool.size_pool({"ocr_pool": {"reserve_cpus": 0}}, cpus=8).torch_threads == 2
    assert ocr_pool.size_pool({"ocr_pool": {"reserve_cpus": 0}}, cpus=7).torch_threads == 1


def test_the_shipped_config_sizes_to_the_machine():
    shipped = yaml.safe_load(Path(CONFIG_PATH).read_text(encoding="utf-8"))
    assert shipped["ocr_pool"]["torch_threads"] == 0
    assert ocr_pool.size_pool(None, cpus=24) == ocr_pool.size_pool(shipped, cpus=24)


def test_the_cpus_are_the_ones_this_process_may_use():
    assert 1 <= ocr_pool.usable_cpus() <= (os.cpu_count() or 1)


class _Torch:
    def __init__(self):
        self.calls = []

    def set_num_threads(self, n):
        self.calls.append((threading.get_ident(), n))


def test_each_thread_that_builds_a_reader_limits_its_own_torch_work(monkeypatch):
    torch = _Torch()
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setattr(ocr_pool, "active", ocr_pool.PoolSize(workers=2, torch_threads=2, cpus=24))
    built = []

    def reader(langs, gpu, verbose):
        built.append((threading.get_ident(), langs, gpu))
        return "reader"
    easyocr = types.SimpleNamespace(Reader=reader)
    thread = threading.Thread(target=lambda: ocr_pool.new_reader(easyocr, gpu=False))
    thread.start()
    thread.join()
    assert torch.calls == [(thread.ident, 2)]
    assert built == [(thread.ident, ["en"], False)]


def test_nothing_is_limited_before_configure_and_torch_is_never_imported(monkeypatch):
    torch = _Torch()
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setattr(ocr_pool, "active", None)
    ocr_pool.limit_torch_threads()
    assert torch.calls == []
    monkeypatch.setattr(ocr_pool, "active", ocr_pool.PoolSize(1, 1, 1))
    monkeypatch.delitem(sys.modules, "torch")
    ocr_pool.limit_torch_threads()
    assert "torch" not in sys.modules


def test_the_analyzer_builds_every_reader_through_the_pool():
    src = Path("wingman/analyzer.py").read_text(encoding="utf-8")
    block = src[src.index("def _get_thread_ocr_reader"):src.index("def _process_respawn_region")]
    assert "ocr_pool.new_reader(easyocr" in block
    for path in Path("wingman").glob("*.py"):
        if path.name != "ocr_pool.py":
            assert "easyocr.Reader(" not in path.read_text(encoding="utf-8"), path


def test_the_analyzers_pool_has_the_configured_workers(monkeypatch):
    from wingman import analyzer as analyzer_module
    cfg = yaml.safe_load(Path(CONFIG_PATH).read_text(encoding="utf-8"))
    cfg = copy.deepcopy(cfg)
    cfg["ocr_pool"]["workers"] = 3
    analyzer = analyzer_module.GameStateAnalyzer(cfg)
    try:
        assert analyzer._ocr_pool.workers == 3
        assert ocr_pool.active == analyzer._ocr_pool
        assert analyzer.ocr_executor._max_workers == 3
    finally:
        analyzer.cleanup()


class _CountingTorch(_Torch):
    def __init__(self, own):
        super().__init__()
        self.own = own

    def get_num_threads(self):
        return self.own


def test_configure_keeps_torchs_own_count_from_before_any_thread_limits_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", _CountingTorch(own=12))
    ocr_pool.configure({}, gpu=False)
    assert ocr_pool.machine_threads == 12
    monkeypatch.delitem(sys.modules, "torch")
    ocr_pool.configure({}, gpu=False)
    assert ocr_pool.machine_threads is None


def test_whole_machine_lends_torchs_own_count_and_gives_the_pools_back(monkeypatch):
    """Anomaly 030: the end-of-round read runs on the machine; the thread's later
    work, a battle pass's, runs on the pool's count again, after an error too."""
    torch = _Torch()
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setattr(ocr_pool, "active", ocr_pool.PoolSize(workers=2, torch_threads=2, cpus=24))
    monkeypatch.setattr(ocr_pool, "machine_threads", 12)
    me = threading.get_ident()
    with ocr_pool.whole_machine():
        assert torch.calls == [(me, 12)]
    assert torch.calls == [(me, 12), (me, 2)]
    with pytest.raises(RuntimeError):
        with ocr_pool.whole_machine():
            raise RuntimeError("OCR failed")
    assert torch.calls[-1] == (me, 2)


def test_whole_machine_changes_nothing_it_cannot_widen(monkeypatch):
    torch = _Torch()
    monkeypatch.setitem(sys.modules, "torch", torch)
    for active, own in ((None, 12),
                        (ocr_pool.PoolSize(2, 2, 24), None),
                        (ocr_pool.PoolSize(2, 2, 4), 2)):
        monkeypatch.setattr(ocr_pool, "active", active)
        monkeypatch.setattr(ocr_pool, "machine_threads", own)
        with ocr_pool.whole_machine():
            pass
    assert torch.calls == []


def test_the_panel_read_does_its_ocr_on_the_whole_machine(monkeypatch):
    """Anomaly 030: on two threads a reader, Impulse's panel read outran ADR 208's
    15 s wait, and the round's score went unread."""
    from contextlib import contextmanager

    import numpy as np

    from wingman import round_performance
    from wingman.crop_region import load_crops
    inside, seen = [], []

    @contextmanager
    def lent():
        inside.append(True)
        yield
        inside.append(False)

    class Reader:
        def readtext(self, *args, **kwargs):
            seen.append(inside[-1])
            return []
    monkeypatch.setattr(ocr_pool, "whole_machine", lent)
    crops = load_crops(yaml.safe_load(Path(CONFIG_PATH).read_text(encoding="utf-8"))["crops"])
    frame = np.zeros((1200, 1920, 3), dtype=np.uint8)
    round_performance.read_panel(Reader(), frame, crops["PERF_SCORE"], crops["PERF_KDA"])
    assert seen and all(seen) and inside[-1] is False


@pytest.mark.slow
def test_a_real_pool_thread_runs_torch_on_the_configured_count():
    """The one end-to-end check: a real reader, built on a real pool thread, leaves
    that thread's torch on the configured count (3 here, a value nothing else uses)."""
    import torch

    from wingman import analyzer as analyzer_module
    before = torch.get_num_threads()
    cfg = copy.deepcopy(yaml.safe_load(Path(CONFIG_PATH).read_text(encoding="utf-8")))
    cfg["ocr_pool"].update(workers=2, torch_threads=3)
    analyzer = analyzer_module.GameStateAnalyzer(cfg)
    try:
        def probe():
            return analyzer_module._get_thread_ocr_reader() is not None, torch.get_num_threads()
        assert analyzer.ocr_executor.submit(probe).result(timeout=300) == (True, 3)

        def lent():   # Anomaly 030: the end-of-round read's count, then the pool's again
            with ocr_pool.whole_machine():
                inside = torch.get_num_threads()
            return inside, torch.get_num_threads()
        own = ocr_pool.machine_threads
        assert analyzer.ocr_executor.submit(lent).result(timeout=300) == (max(own, 3), 3)
    finally:
        analyzer.cleanup()
        torch.set_num_threads(before)
