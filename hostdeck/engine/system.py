"""Lecture de l'état du système, sans droits root et sans shell."""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def read_os_release(root: Path = Path("/")) -> dict[str, str]:
    data: dict[str, str] = {}
    path = root / "etc/os-release"
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                data[key.strip()] = value
    except OSError:
        pass
    return data


def read_meminfo(root: Path = Path("/")) -> dict[str, int]:
    """Retourne les valeurs de /proc/meminfo en kilo-octets."""
    data: dict[str, int] = {}
    try:
        with open(root / "proc/meminfo", "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                parts = rest.strip().split()
                if parts and parts[0].isdigit():
                    data[key.strip()] = int(parts[0])
    except OSError:
        pass
    return data


def systemd_running(root: Path = Path("/")) -> bool:
    """Vrai si systemd est le gestionnaire de services actif."""
    return (root / "run/systemd/system").is_dir()


def selinux_state(root: Path = Path("/")) -> str | None:
    """Retourne ``enforcing``, ``permissive`` ou ``None`` (SELinux absent)."""
    path = root / "sys/fs/selinux/enforce"
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return "enforcing" if value == "1" else "permissive"


def read_system_info(root: Path = Path("/")) -> dict:
    os_release = read_os_release(root)
    meminfo = read_meminfo(root)
    uname = os.uname()
    return {
        "distro": os_release.get("PRETTY_NAME") or os_release.get("NAME") or "",
        "distro_id": os_release.get("ID", ""),
        "kernel": uname.release,
        "arch": uname.machine,
        "hostname": uname.nodename,
        "mem_total_kb": meminfo.get("MemTotal"),
        "mem_available_kb": meminfo.get("MemAvailable"),
        "selinux": selinux_state(root),
        "systemd": systemd_running(root),
    }


def detect_firewalld(which=shutil.which, run=None) -> bool | None:
    """Retourne True (actif), False (arrêté) ou None (firewall-cmd absent)."""
    if which("firewall-cmd") is None:
        return None
    if run is None:
        return None
    result = run(["firewall-cmd", "--state"])
    if getattr(result, "returncode", 1) != 0:
        return False
    return (getattr(result, "stdout", "") or "").strip() == "running"
