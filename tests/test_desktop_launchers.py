import json
import os
from pathlib import Path
import subprocess
import time


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "scripts" / "wingman-desktop-launcher.sh"


def test_desktop_entries_launch_without_a_terminal():
    for target in ("r", "r1", "r2", "r3", "r4"):
        app_id = f"org.wingman.Wingman{target.upper()}"
        entry = ROOT / "examples" / "linux" / f"{app_id}.desktop"
        values = {
            line.split("=", 1)[0]: line.split("=", 1)[1]
            for line in entry.read_text().splitlines()
            if "=" in line
        }
        assert values["Terminal"] == "false"
        assert values["Exec"].endswith(f" {target}")


def test_reinstall_lets_gnome_shell_drop_the_old_entries(tmp_path):
    """GNOME Shell keeps an app whose name, Exec, comment and icon are unchanged,
    so a Terminal= change alone never reached the dash (ADR 244). The installer
    removes the old entries and waits before writing the new ones."""
    data_home = tmp_path / "data"
    applications = data_home / "applications"
    applications.mkdir(parents=True)
    for target in ("r", "r1", "r2", "r3", "r4"):
        (applications / f"org.wingman.Wingman{target.upper()}.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=old\nExec=old\nTerminal=true\n"
        )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sleep = bin_dir / "sleep"
    sleep.write_text(
        "#!/usr/bin/env bash\n"
        'ls "$WINGMAN_TEST_APPLICATIONS" > "$WINGMAN_TEST_SLEEP_LOG"\n'
    )
    sleep.chmod(0o755)
    env = os.environ.copy()
    env.update(
        HOME=str(tmp_path),
        XDG_DATA_HOME=str(data_home),
        XDG_DESKTOP_DIR=str(tmp_path / "Desktop"),
        PATH=f"{bin_dir}:{env['PATH']}",
        WINGMAN_TEST_APPLICATIONS=str(applications),
        WINGMAN_TEST_SLEEP_LOG=str(tmp_path / "sleep.log"),
    )

    result = subprocess.run(
        [ROOT / "scripts" / "install-launchers.sh", "install"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr

    during_wait = (tmp_path / "sleep.log").read_text().split()
    assert not [name for name in during_wait if name.startswith("org.wingman.")]
    for target in ("r", "r1", "r2", "r3", "r4"):
        entry = applications / f"org.wingman.Wingman{target.upper()}.desktop"
        assert "Terminal=false" in entry.read_text().splitlines()


def _environment(tmp_path, *, block=False):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    make = bin_dir / "make"
    make.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        "with open(os.environ['WINGMAN_TEST_MAKE_LOG'], 'a') as log:\n"
        "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if os.environ.get('WINGMAN_TEST_MAKE_STARTED'):\n"
        "    open(os.environ['WINGMAN_TEST_MAKE_STARTED'], 'w').close()\n"
        "    time.sleep(0.4)\n"
    )
    make.chmod(0o755)
    env = os.environ.copy()
    env.update(
        HOME=str(tmp_path),
        PATH=f"{bin_dir}:{env['PATH']}",
        WINGMAN_TEST_MAKE_LOG=str(tmp_path / "make.log"),
    )
    if block:
        env["WINGMAN_TEST_MAKE_STARTED"] = str(tmp_path / "make.started")
    return env


def test_launcher_forwards_each_make_target(tmp_path):
    env = _environment(tmp_path)

    for target in ("r", "r1", "r2", "r3", "r4"):
        result = subprocess.run([LAUNCHER, target], env=env, check=False)
        assert result.returncode == 0

    calls = [json.loads(line) for line in (tmp_path / "make.log").read_text().splitlines()]
    assert calls == [["-C", str(ROOT), target] for target in ("r", "r1", "r2", "r3", "r4")]


def test_launcher_refuses_a_second_instance(tmp_path):
    env = _environment(tmp_path, block=True)
    first = subprocess.Popen([LAUNCHER, "r"], env=env)
    try:
        started = Path(env["WINGMAN_TEST_MAKE_STARTED"])
        deadline = time.monotonic() + 3
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert started.exists(), "first launch did not reach make"

        second = subprocess.run([LAUNCHER, "r2"], env=env, capture_output=True, text=True)
        assert second.returncode == 73
        assert "Another Wingman launcher is already running" in second.stderr
        assert len((tmp_path / "make.log").read_text().splitlines()) == 1
    finally:
        first.wait(timeout=3)


def _proton_root(tmp_path, *installed):
    """PROTON_ROOT as the Makefile resolves it with no override in the
    environment, which is what a GNOME launcher sees (ADR 244 D5)."""
    proton_dir = tmp_path / "proton"
    for name in installed:
        (proton_dir / name).mkdir(parents=True)
        (proton_dir / name / "toolmanifest.vdf").write_text("")
    env = {k: v for k, v in os.environ.items() if k not in ("PROTON_ROOT", "MAKEFLAGS", "MAKELEVEL")}
    result = subprocess.run(
        ["make", "-s", "--no-print-directory", "-C", str(ROOT),
         f"HEROIC_PROTON_DIR={proton_dir}",
         "--eval", "_wingman_proton_root: ; @echo $(PROTON_ROOT)",
         "_wingman_proton_root"],
        env=env, capture_output=True, text=True, check=True,
    )
    return result.stdout.strip(), proton_dir


def test_proton_root_finds_the_build_heroic_installed(tmp_path):
    """Impulse has only Proton-CachyOS-latest. Its ~/.bashrc export of
    PROTON_ROOT never reached the launcher, so umu-run got the GE-Proton default
    and exited, leaving a black nested display (ADR 244 D5)."""
    root, proton_dir = _proton_root(tmp_path, "Proton-CachyOS-latest")
    assert root == str(proton_dir / "Proton-CachyOS-latest")


def test_proton_root_prefers_ge_proton(tmp_path):
    root, proton_dir = _proton_root(tmp_path, "Proton-CachyOS-latest", "GE-Proton-latest")
    assert root == str(proton_dir / "GE-Proton-latest")


def test_proton_root_names_the_default_when_nothing_is_installed(tmp_path):
    root, proton_dir = _proton_root(tmp_path)
    assert root == str(proton_dir / "GE-Proton-latest")
