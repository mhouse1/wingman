import json
import os
from pathlib import Path
import subprocess
import time

from wingman import machine_state


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "scripts" / "wingman-desktop-launcher.sh"
TARGETS = (*machine_state.TARGETS, *machine_state.TEAM_TARGETS)


REPLACED = [f"org.wingman.Wingman{t.capitalize()}"                        # ADR 244's icons
            for t in (*machine_state.TARGETS, "alpha", "bravo", "charlie", "delta")]
LAUNCHER_ID = "org.wingman.Launcher"


def test_the_one_entry_opens_the_window_and_its_menu_starts_each_team():
    text = (ROOT / "examples" / "linux" / f"{LAUNCHER_ID}.desktop").read_text()
    assert "Terminal=false" in text.splitlines()
    assert "Exec=wingman-launcher.sh\n" in text
    teams = machine_state.TEAM_TARGETS
    assert f"Actions={';'.join(teams)};" in text.splitlines()
    for team in teams:
        assert f"[Desktop Action {team}]" in text and f"--start {team}\n" in text
    shipped = {f.stem for d in ("linux", "icon") for f in (ROOT / "examples" / d).iterdir()}
    assert not shipped & set(REPLACED)


def _install(tmp_path, *args):
    """The installer on a home folder of its own. `gsettings` is a stand-in: the real one would
    edit the pins of whoever runs the tests."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    pins = tmp_path / "pins"
    tools = {
        "sleep": 'ls "$WINGMAN_TEST_APPLICATIONS" > "$WINGMAN_TEST_SLEEP_LOG"\n',
        "gsettings": 'case $1 in list-keys) echo favorite-apps;; get) cat "$WINGMAN_TEST_PINS";;\n'
                     ' set) printf "%s\\n" "$4" > "$WINGMAN_TEST_PINS";; esac\n',
        "gio": "exit 0\n",
    }
    for name, body in tools.items():
        (bin_dir / name).write_text("#!/usr/bin/env bash\n" + body)
        (bin_dir / name).chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "data"),
           "XDG_DESKTOP_DIR": str(tmp_path / "Desktop"),
           "PATH": f"{bin_dir}:{os.environ['PATH']}", "WINGMAN_TEST_PINS": str(pins),
           "WINGMAN_TEST_APPLICATIONS": str(tmp_path / "data" / "applications"),
           "WINGMAN_TEST_SLEEP_LOG": str(tmp_path / "sleep.log")}
    result = subprocess.run([ROOT / "scripts" / "install-launchers.sh", *args], env=env,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return pins.read_text().strip()


def _old_icons(tmp_path):
    for folder in ("data/applications", "Desktop", "data/icons/hicolor/scalable/apps"):
        (tmp_path / folder).mkdir(parents=True)
        for name in REPLACED:
            suffix = "svg" if "icons" in folder else "desktop"
            (tmp_path / folder / f"{name}.{suffix}").write_text("[Desktop Entry]\nName=old\n")
    pins = ["code.desktop", *(f"{n}.desktop" for n in REPLACED), "trial.desktop"]
    (tmp_path / "pins").write_text(str(pins) + "\n")


def test_the_installer_puts_one_icon_in_place_of_the_nine(tmp_path):
    _old_icons(tmp_path)
    pins = _install(tmp_path, "install", "--desktop", "--pin")
    assert pins == f"['code.desktop', 'trial.desktop', '{LAUNCHER_ID}.desktop']"
    left = {f.stem for f in tmp_path.rglob("org.wingman.*")}
    assert left == {LAUNCHER_ID}
    entry = tmp_path / "data" / "applications" / f"{LAUNCHER_ID}.desktop"
    script = ROOT / "scripts" / "wingman-launcher.sh"
    commands = [ln for ln in entry.read_text().splitlines() if ln.startswith("Exec=")]
    assert commands == [f"Exec={script}", *(f"Exec={script} --start {t}"
                                            for t in machine_state.TEAM_TARGETS)]
    assert (tmp_path / "Desktop" / entry.name).read_text() == entry.read_text()


def test_a_reinstall_lets_gnome_shell_drop_the_old_entry_first(tmp_path):
    """GNOME Shell keeps an app whose name, Exec, comment and icon are unchanged, so the
    installer removes the entry and waits before it writes the new one (ADR 244 D2)."""
    (tmp_path / "pins").write_text("@as []\n")
    _install(tmp_path, "install")
    assert not (tmp_path / "sleep.log").exists()              # nothing to wait for the first time
    _install(tmp_path, "install")
    assert LAUNCHER_ID not in (tmp_path / "sleep.log").read_text()


def test_uninstall_leaves_nothing_of_either(tmp_path):
    _old_icons(tmp_path)
    _install(tmp_path, "install", "--desktop", "--pin")
    assert _install(tmp_path, "uninstall") == "['code.desktop', 'trial.desktop']"
    assert not list(tmp_path.rglob("org.wingman.*"))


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

    for target in TARGETS:
        result = subprocess.run([LAUNCHER, target], env=env, check=False)
        assert result.returncode == 0

    calls = [json.loads(line) for line in (tmp_path / "make.log").read_text().splitlines()]
    assert calls == [["-C", str(ROOT), target] for target in TARGETS]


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
