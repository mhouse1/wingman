"""Design 023: the machine card, the facts that say which machine, code, config and data flew.

The card goes into the run file's `host` block (ADR 095) and from there into VEDA's Postgres. The
repository is public and log lines get quoted into tracked documents, so the log carries only the
card's hash (`log_line`), never the card.

Every reader is best effort: a fact that cannot be read is None, and nothing here raises. Standard
library only, and no module that loads EasyOCR or torch: main passes the OCR device in.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from . import ocr_pool

logger = logging.getLogger(__name__)

# Keys that differ per machine by design, left out of `config_hash` so equal hashes mean equal
# flying config: the fleet's own keys, the nested display, the invite acceptor, the dashboard
# switches, the HUD calibration and the OCR pool's sizing (ADR 253; the card's `ocr_workers` and
# `torch_threads` say what it came to).
PER_MACHINE_KEYS = ("fleet", "nested", "accept_invite", "score_dashboard", "squadron_ranking",
                    "hud", "ocr_pool")

# Fields read again at session end; the card's hash leaves them out, as they change in-session.
END_FIELDS = ("cpu_temp_c", "cpu_mhz")

_SYS = Path("/sys")
_PROC = Path("/proc")
_HEROIC_PROTON = Path(".var/app/com.heroicgameslauncher.hgl/config/heroic/tools/proton")
_PROTON_CANDIDATES = ("GE-Proton-latest", "Proton-CachyOS-latest")   # as the Makefile's


def _read(path: Path) -> "str | None":
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _run(cmd: "list[str]", timeout: float = 2.0) -> "str | None":
    if shutil.which(cmd[0]) is None:
        return None
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def cpu_model(proc: Path = _PROC) -> "str | None":
    text = _read(proc / "cpuinfo") or ""
    for line in text.splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.processor() or None


def mem_gb(proc: Path = _PROC) -> "float | None":
    for line in (_read(proc / "meminfo") or "").splitlines():
        if line.startswith("MemTotal:"):
            try:
                return round(int(line.split()[1]) / 1024 / 1024, 1)
            except (IndexError, ValueError):
                return None
    return None


def gpu() -> "str | None":
    """The first display controller: nvidia-smi's name, else lspci's description."""
    name = _run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"])
    if name:
        return name.splitlines()[0].strip()
    out = _run(["lspci", "-mm"]) or ""
    for line in out.splitlines():
        if '"VGA compatible controller"' in line or '"3D controller"' in line:
            parts = [p for p in line.split('"') if p.strip()]
            # slot, class, vendor, device, ...
            if len(parts) >= 4:
                return f"{parts[2]} {parts[3]}".strip()
    return None


def os_release(etc: Path = Path("/etc")) -> "str | None":
    for line in (_read(etc / "os-release") or "").splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"')
    return None


def power_source(sys_root: Path = _SYS) -> "str | None":
    """`ac`, `battery`, or None when unknown. A battery that powers a device (a mouse, a headset)
    is not the machine's: its `scope` is Device."""
    base = sys_root / "class" / "power_supply"
    try:
        supplies = sorted(base.iterdir())
    except OSError:
        return None
    mains, system_battery = [], False
    for s in supplies:
        kind = _read(s / "type")
        if kind == "Mains":
            mains.append(_read(s / "online") == "1")
        elif kind == "Battery" and _read(s / "scope") != "Device":
            system_battery = True
    if any(mains):
        return "ac"
    if system_battery:
        return "battery"
    return "ac"           # no supply but the wall: a desktop


def power_profile(sys_root: Path = _SYS) -> "str | None":
    return _run(["powerprofilesctl", "get"]) or _read(sys_root / "firmware" / "acpi" /
                                                      "platform_profile")


def cpu_temp_c(sys_root: Path = _SYS) -> "float | None":
    """The CPU package temperature: coretemp's `Package id 0`, k10temp's Tctl, or the
    x86_pkg_temp thermal zone."""
    try:
        hwmons = sorted((sys_root / "class" / "hwmon").iterdir())
    except OSError:
        hwmons = []
    for hw in hwmons:
        if _read(hw / "name") not in ("coretemp", "k10temp", "zenpower"):
            continue
        for label in sorted(hw.glob("temp*_label")):
            if _read(label) in ("Package id 0", "Tctl", "Tdie"):
                raw = _read(label.with_name(label.name.replace("_label", "_input")))
                if raw and raw.lstrip("-").isdigit():
                    return round(int(raw) / 1000.0, 1)
    try:
        zones = sorted((sys_root / "class" / "thermal").glob("thermal_zone*"))
    except OSError:
        zones = []
    for z in zones:
        if _read(z / "type") == "x86_pkg_temp":
            raw = _read(z / "temp")
            if raw and raw.lstrip("-").isdigit():
                return round(int(raw) / 1000.0, 1)
    return None


def cpu_mhz(sys_root: Path = _SYS) -> "float | None":
    """The mean current frequency over the CPUs, MHz."""
    vals = []
    for f in (sys_root / "devices" / "system" / "cpu").glob("cpu[0-9]*/cpufreq/scaling_cur_freq"):
        raw = _read(f)
        if raw and raw.isdigit():
            vals.append(int(raw))
    return round(sum(vals) / len(vals) / 1000.0) if vals else None


def proton(home: "Path | None" = None) -> "str | None":
    """The Proton build the launch target picks: its version file's name, e.g. GE-Proton10-34."""
    base = (home or Path.home()) / _HEROIC_PROTON
    for cand in _PROTON_CANDIDATES:
        text = _read(base / cand / "version")
        if text:
            parts = text.split()
            return parts[-1] if parts else None
    return None


def display_host(sys_root: Path = _SYS) -> "str | None":
    """The desktop's size: the preferred mode of the first connected display, e.g. 3840x1600.
    From the kernel's DRM connectors, so it needs no X connection."""
    try:
        connectors = sorted((sys_root / "class" / "drm").glob("card*-*"))
    except OSError:
        return None
    for c in connectors:
        if _read(c / "status") == "connected":
            modes = (_read(c / "modes") or "").splitlines()
            if modes:
                return modes[0].strip()
    return None


def ocr_device(cfg: dict) -> str:
    """Where EasyOCR reads: `cuda` when the config asks for the GPU and torch, which the
    analyzer has loaded by then, sees one; else `cpu`. Never imports torch itself."""
    want = bool(((cfg or {}).get("respawn_detection") or {}).get("use_gpu", False))
    torch = sys.modules.get("torch")
    try:
        has = bool(torch is not None and torch.cuda.is_available())
    except Exception:
        has = False
    return "cuda" if want and has else "cpu"


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def config_hash(cfg: dict) -> str:
    """The merged config's hash, less the keys that differ per machine by design."""
    flying = {k: v for k, v in (cfg or {}).items() if k not in PER_MACHINE_KEYS}
    return hashlib.sha256(_canonical(flying)).hexdigest()[:16]


def terrain_maps(cfg: dict, repo: Path) -> "list[str]":
    """The terrain service's maps whose data is on this machine (Design 020)."""
    maps = ((cfg or {}).get("terrain_service") or {}).get("maps") or {}
    have = []
    for name, entry in sorted(maps.items()):
        if not isinstance(entry, dict):
            continue
        files = [entry.get("minimap"), entry.get("height")]
        if all(isinstance(f, str) and (repo / f).is_file() for f in files):
            have.append(name)
    return have


def trial_shares_hash(repo: Path) -> "str | None":
    """One hash over the trial shares the session flew (test_screenshots/trials/*.json)."""
    folder = repo / "test_screenshots" / "trials"
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    if not files:
        return None
    h = hashlib.sha256()
    for f in files:
        try:
            h.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
        except OSError:
            continue
    return h.hexdigest()[:16]


def git_head(repo: Path) -> "str | None":
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True,
                              text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (proc.stdout.strip() or None) if proc.returncode == 0 else None


def tree_hash(repo: Path) -> "str | None":
    try:
        from wingman.fleet import snapshot_tree
        return snapshot_tree(repo)
    except Exception as exc:          # a checkout without git, a locked index: no tree
        logger.debug("machine card: no tree hash: %s", exc)
        return None


def collect(cfg: dict, repo: Path, *, overlay_keys: "list[str] | None" = None,
            fleet_name: "str | None" = None, display_host: "str | None" = None,
            display_game: "str | None" = None, ocr_device: "str | None" = None) -> dict:
    """The card at session start. Each field is None when it cannot be read."""
    repo = Path(repo)
    pool = ocr_pool.size_pool(cfg)
    card = {
        "hostname": socket.gethostname().split(".")[0].lower(),
        "fleet_name": fleet_name,
        "cpu_model": cpu_model(),
        "threads": os.cpu_count(),
        "mem_gb": mem_gb(),
        "gpu": gpu(),
        "os_release": os_release(),
        "kernel": platform.release() or None,
        "power_source": power_source(),
        "power_profile": power_profile(),
        "cpu_temp_c": cpu_temp_c(),
        "cpu_mhz": cpu_mhz(),
        "display_host": display_host,
        "display_game": display_game,
        "proton": proton(),
        "ocr_device": ocr_device,
        "ocr_workers": pool.workers,         # ADR 253: sized to this machine
        "torch_threads": pool.torch_threads,
        "git_head": git_head(repo),
        "tree": tree_hash(repo),
        "config_hash": config_hash(cfg),
        "overlay_keys": sorted(overlay_keys or []),
        "terrain_maps": terrain_maps(cfg, repo),
        "trial_shares_hash": trial_shares_hash(repo),
    }
    card["card_hash"] = card_hash(card)
    return card


def card_hash(card: dict) -> str:
    """The card's identity: every field known at start but the in-session readings."""
    stable = {k: v for k, v in card.items() if k not in END_FIELDS and k != "card_hash"}
    return hashlib.sha256(_canonical(stable)).hexdigest()[:12]


def end_readings() -> dict:
    """The fields read again at session end, under `<field>_end`."""
    return {"cpu_temp_c_end": cpu_temp_c(), "cpu_mhz_end": cpu_mhz()}


def log_line(card: dict) -> str:
    """The one startup log line: the host's name and the card's hash, nothing else."""
    name = card.get("fleet_name") or card.get("hostname") or "unknown"
    return f"FLEET: host={name} card={card.get('card_hash') or card_hash(card)}"
