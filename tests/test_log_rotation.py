"""A start moves the previous log to logs/, and never onto an archive that exists.

2026-12-13: a start refused by the single-instance guard (SAF-014) rotated the
running session's log at 08:26:40 and left a 2.3 KB log of its own with the same
last-write second. The next start's rename replaced the session's 5.9 MB log.
"""

import os
from pathlib import Path

from wingman.main import _rotate_previous_log

REPO = Path(__file__).resolve().parent.parent


def _log(path, text, mtime=1765632400):
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def test_the_previous_log_moves_to_logs_under_its_last_write_time(tmp_path):
    log = _log(tmp_path / "wingman.log", "session\n")
    moved = _rotate_previous_log(log)
    assert not log.exists()
    assert moved.parent == tmp_path / "logs" and moved.read_text(encoding="utf-8") == "session\n"
    assert moved.name.startswith("wingman_") and moved.suffix == ".log"


def test_an_archive_with_the_same_stamp_is_never_replaced(tmp_path):
    session = _rotate_previous_log(_log(tmp_path / "wingman.log", "the session, 5.9 MB\n"))
    refused = _rotate_previous_log(_log(tmp_path / "wingman.log", "the refused start\n"))
    third = _rotate_previous_log(_log(tmp_path / "wingman.log", "a third\n"))
    assert session.read_text(encoding="utf-8") == "the session, 5.9 MB\n"
    assert refused.read_text(encoding="utf-8") == "the refused start\n"
    assert third.read_text(encoding="utf-8") == "a third\n"
    assert refused.name == session.stem + "_2.log" and third.name == session.stem + "_3.log"
    # The archive globs every reader uses (round-scores, trial-backfill, the pruning) match them.
    assert sorted((tmp_path / "logs").glob("wingman_*.log")) == sorted([session, refused, third])


def test_no_log_or_an_empty_one_is_left_alone(tmp_path):
    assert _rotate_previous_log(tmp_path / "wingman.log") is None
    empty = _log(tmp_path / "wingman.log", "")
    assert _rotate_previous_log(empty) is None and empty.exists()
    assert not (tmp_path / "logs").exists()


def test_a_failed_rotation_warns_and_does_not_raise(tmp_path, capsys):
    log = _log(tmp_path / "wingman.log", "session\n")
    (tmp_path / "logs").write_text("a file where the folder goes", encoding="utf-8")
    assert _rotate_previous_log(log) is None
    assert log.exists() and "could not rotate previous log" in capsys.readouterr().err


def test_main_rotates_through_it():
    src = (REPO / "wingman" / "main.py").read_text(encoding="utf-8")
    assert src.count("_rotate_previous_log(Path(args.log_file))") == 1
    assert src.count(".rename(") == 1          # the helper's: no other rename of a log
