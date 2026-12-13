"""Design 018 Phase 2: the score ingest wingman runs before the ADR 202 wait."""

import logging

from wingman import score_ingest

LOG = logging.getLogger("test_score_ingest")


def _fake_script(monkeypatch, tmp_path, body, timeout_s=30.0):
    script = tmp_path / "round-scores.py"
    script.write_text("import sys, time\n" + body)
    monkeypatch.setattr(score_ingest, "SCRIPT", script)
    monkeypatch.setattr(score_ingest, "TIMEOUT_S", timeout_s)


def test_the_script_and_its_command_are_the_ones_make_r_runs():
    assert score_ingest.SCRIPT.name == "round-scores.py" and score_ingest.SCRIPT.is_file()


def test_runs_after_session_and_logs_its_output(monkeypatch, tmp_path, caplog):
    _fake_script(monkeypatch, tmp_path, "print('round-scores: loaded', sys.argv[1:])\n")
    with caplog.at_level(logging.INFO, logger=LOG.name):
        assert score_ingest.ingest_scores(LOG) is False
    assert "round-scores: loaded ['after-session']" in caplog.text


def test_a_hung_ingest_is_killed_at_the_timeout(monkeypatch, tmp_path, caplog):
    _fake_script(monkeypatch, tmp_path, "time.sleep(30)\n", timeout_s=0.5)
    with caplog.at_level(logging.WARNING, logger=LOG.name):
        assert score_ingest.ingest_scores(LOG) is False
    assert "killed" in caplog.text


def test_ctrl_c_lets_the_ingest_finish_and_reports_a_stop(monkeypatch):
    class _Proc:
        pid = -1
        calls = 0

        def communicate(self, timeout=None):
            _Proc.calls += 1
            if _Proc.calls == 1:
                raise KeyboardInterrupt
            return "round-scores: loaded\n", None

    monkeypatch.setattr(score_ingest.subprocess, "Popen", lambda *a, **k: _Proc())
    assert score_ingest.ingest_scores(LOG) is True
    assert _Proc.calls == 2                           # waited for it after the Ctrl-C


def test_an_ingest_that_cannot_start_does_not_stop_the_cycle(monkeypatch):
    def _fail(*_a, **_k):
        raise OSError("no interpreter")
    monkeypatch.setattr(score_ingest.subprocess, "Popen", _fail)
    assert score_ingest.ingest_scores(LOG) is False
