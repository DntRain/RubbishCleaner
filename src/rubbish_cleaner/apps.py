"""Installed software discovery and safe uninstaller (Pacman, AUR, Orphans, Flatpak, AppImage)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .config import DeletionMode, xdg_cache_home, xdg_config_home, xdg_data_home
from .models import format_bytes
from .safety import delete_permanently, get_path_size, is_protected_path, move_to_trash

AppSource = Literal["pacman", "aur", "orphan", "flatpak", "appimage"]

# Core Arch Linux system packages that should never be uninstalled accidentally.
_PROTECTED_EXACT = {
    "base",
    "base-devel",
    "bash",
    "coreutils",
    "cryptsetup",
    "dbus",
    "dbus-broker",
    "device-mapper",
    "dhcpcd",
    "e2fsprogs",
    "efibootmgr",
    "filesystem",
    "findutils",
    "gawk",
    "gcc",
    "gcc-libs",
    "gdm",
    "glibc",
    "gnupg",
    "grep",
    "grub",
    "gzip",
    "hyprland",
    "intel-ucode",
    "amd-ucode",
    "iproute2",
    "iputils",
    "iwd",
    "kbd",
    "kmod",
    "less",
    "linux",
    "linux-firmware",
    "linux-headers",
    "linux-lts",
    "linux-lts-headers",
    "linux-zen",
    "linux-zen-headers",
    "lvm2",
    "mesa",
    "mkinitcpio",
    "networkmanager",
    "niri",
    "openssh",
    "openssl",
    "pacman",
    "pam",
    "pipewire",
    "plasma-desktop",
    "plasma-meta",
    "polkit",
    "procps-ng",
    "psmisc",
    "python",
    "sddm",
    "sed",
    "shadow",
    "sudo",
    "systemd",
    "systemd-libs",
    "systemd-sysvcompat",
    "tar",
    "util-linux",
    "wayland",
    "wpa_supplicant",
    "xorg-server",
    "zsh",
}

_PROTECTED_PREFIXES = (
    "linux-firmware",
    "nvidia",
    "lib32-nvidia",
    "systemd-",
    "glibc",
)

_SIZE_RE = re.compile(r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*([A-Za-z]+)?\s*$")

_SIZE_UNITS = {
    "b": 1,
    "byte": 1,
    "bytes": 1,
    "k": 1000,
    "kb": 1000,
    "kib": 1024,
    "m": 1000**2,
    "mb": 1000**2,
    "mib": 1024**2,
    "g": 1000**3,
    "gb": 1000**3,
    "gib": 1024**3,
    "t": 1000**4,
    "tb": 1000**4,
    "tib": 1024**4,
}


def parse_human_size(text: str) -> int:
    """Parse human-readable size strings like '8.30 MiB' or '537.3 MB' into bytes."""
    cleaned = text.replace("\xa0", " ").strip()
    if not cleaned:
        return 0
    match = _SIZE_RE.match(cleaned)
    if not match:
        return 0
    num = float(match.group(1).replace(",", "."))
    unit = (match.group(2) or "b").lower()
    factor = _SIZE_UNITS.get(unit, 1)
    return int(num * factor)


@dataclass
class InstalledApp:
    """Represents an installed package or standalone application."""

    source: AppSource
    app_id: str
    name: str
    version: str = ""
    size_bytes: int = 0
    description: str = ""
    install_date: str = ""
    required_by: list[str] = field(default_factory=list)
    protected: bool = False
    protected_reason: str = ""
    file_path: Path | None = None

    @property
    def unique_key(self) -> str:
        return f"{self.source}:{self.app_id}"

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "app_id": self.app_id,
            "name": self.name,
            "version": self.version,
            "size_bytes": self.size_bytes,
            "size_human": format_bytes(self.size_bytes),
            "description": self.description,
            "install_date": self.install_date,
            "required_by": self.required_by,
            "protected": self.protected,
            "protected_reason": self.protected_reason,
            "file_path": str(self.file_path) if self.file_path else None,
        }


@dataclass
class UninstallOutcome:
    """Result summary for an uninstall operation."""

    succeeded: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    purged_paths: list[Path] = field(default_factory=list)
    estimated_freed_bytes: int = 0


def _check_pacman_protection(pkg_name: str, required_by: list[str]) -> tuple[bool, str]:
    lower = pkg_name.lower()
    if lower in _PROTECTED_EXACT or any(lower.startswith(p) for p in _PROTECTED_PREFIXES):
        return True, "系统核心组件（保护锁，避免破坏系统）"
    for req in required_by:
        req_l = req.lower()
        if req_l in _PROTECTED_EXACT or any(req_l.startswith(p) for p in _PROTECTED_PREFIXES):
            return True, f"被系统核心包 {req} 依赖"
    return False, ""


def parse_pacman_qi_output(
    text: str,
    foreign_pkgs: set[str] | None = None,
    *,
    is_orphan: bool = False,
) -> list[InstalledApp]:
    """Parse output of `LC_ALL=C pacman -Qei` or `pacman -Qtdi`."""
    foreign = foreign_pkgs or set()
    apps: list[InstalledApp] = []
    blocks = re.split(r"\n\s*\n", text.strip())
    for block in blocks:
        if not block.strip():
            continue
        fields: dict[str, str] = {}
        last_key: str | None = None
        for line in block.splitlines():
            if ":" in line and not line.startswith(" "):
                k, v = line.split(":", 1)
                last_key = k.strip()
                fields[last_key] = v.strip()
            elif last_key is not None:
                fields[last_key] = f"{fields[last_key]} {line.strip()}".strip()

        name = fields.get("Name", "").strip()
        if not name:
            continue
        req_raw = fields.get("Required By", "None").strip()
        required_by = [] if req_raw in ("", "None") else req_raw.split()

        if is_orphan:
            source: AppSource = "orphan"
        elif name in foreign:
            source = "aur"
        else:
            source = "pacman"

        protected, prot_reason = _check_pacman_protection(name, required_by)
        apps.append(
            InstalledApp(
                source=source,
                app_id=name,
                name=name,
                version=fields.get("Version", ""),
                size_bytes=parse_human_size(fields.get("Installed Size", "0 B")),
                description=fields.get("Description", ""),
                install_date=fields.get("Install Date", ""),
                required_by=required_by,
                protected=protected,
                protected_reason=prot_reason,
            )
        )
    return apps


def parse_flatpak_output(text: str) -> list[InstalledApp]:
    """Parse output of `LC_ALL=C flatpak list --app --columns=application,name,size,origin`."""
    apps: list[InstalledApp] = []
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("Application ID"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            # Fallback if flatpak spaced columns instead of tabs
            parts = re.split(r"\s{2,}", raw)
        if len(parts) < 3:
            continue
        app_id = parts[0].strip()
        name = parts[1].strip() or app_id
        size_bytes = parse_human_size(parts[2].strip())
        origin = parts[3].strip() if len(parts) >= 4 else "flatpak"
        apps.append(
            InstalledApp(
                source="flatpak",
                app_id=app_id,
                name=name,
                size_bytes=size_bytes,
                description=f"Flatpak 应用 ({origin})",
            )
        )
    return apps


def _scan_pacman_apps(include_orphans: bool = True) -> list[InstalledApp]:
    if not shutil.which("pacman"):
        return []
    env = {**os.environ, "LC_ALL": "C"}

    foreign_pkgs: set[str] = set()
    proc_m = subprocess.run(["pacman", "-Qmq"], capture_output=True, text=True, env=env, check=False)
    if proc_m.returncode == 0:
        foreign_pkgs = {line.strip() for line in proc_m.stdout.splitlines() if line.strip()}

    apps: list[InstalledApp] = []
    proc_e = subprocess.run(["pacman", "-Qei"], capture_output=True, text=True, env=env, check=False)
    if proc_e.returncode == 0:
        apps.extend(parse_pacman_qi_output(proc_e.stdout, foreign_pkgs, is_orphan=False))

    if include_orphans:
        proc_o = subprocess.run(["pacman", "-Qtdi"], capture_output=True, text=True, env=env, check=False)
        if proc_o.returncode == 0 and proc_o.stdout.strip():
            existing_ids = {a.app_id for a in apps}
            orphans = parse_pacman_qi_output(proc_o.stdout, foreign_pkgs, is_orphan=True)
            apps.extend(o for o in orphans if o.app_id not in existing_ids)
    return apps


def _scan_flatpak_apps() -> list[InstalledApp]:
    if not shutil.which("flatpak"):
        return []
    env = {**os.environ, "LC_ALL": "C"}
    proc = subprocess.run(
        ["flatpak", "list", "--app", "--columns=application,name,size,origin"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return parse_flatpak_output(proc.stdout)


def scan_appimages(directories: list[Path] | None = None, home: Path | None = None) -> list[InstalledApp]:
    """Discover standalone .AppImage executables in common user directories."""
    h = (home or Path.home()).resolve()
    dirs = directories or [
        h / "Applications",
        h / "AppImages",
        h / "Downloads",
        h / ".local" / "bin",
    ]
    apps: list[InstalledApp] = []
    seen: set[Path] = set()
    for base in dirs:
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink() or not entry.is_file():
                continue
            if not entry.name.lower().endswith(".appimage"):
                continue
            resolved = entry.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            apps.append(
                InstalledApp(
                    source="appimage",
                    app_id=str(entry),
                    name=entry.stem,
                    size_bytes=get_path_size(entry),
                    description=f"AppImage 便携应用 ({entry.parent})",
                    file_path=entry,
                )
            )
    return apps


def list_installed_apps(
    sources: list[str] | None = None,
    *,
    home: Path | None = None,
) -> list[InstalledApp]:
    """List installed applications across Pacman, AUR, Orphans, Flatpak, and AppImage."""
    want = set(sources) if sources else {"pacman", "aur", "orphan", "flatpak", "appimage"}
    apps: list[InstalledApp] = []

    if want & {"pacman", "aur", "orphan"}:
        pac_apps = _scan_pacman_apps(include_orphans="orphan" in want)
        apps.extend(a for a in pac_apps if a.source in want)

    if "flatpak" in want:
        apps.extend(_scan_flatpak_apps())

    if "appimage" in want:
        apps.extend(scan_appimages(home=home))

    apps.sort(key=lambda a: (-a.size_bytes, a.name.lower()))
    return apps


def find_leftover_paths(app: InstalledApp, home: Path | None = None) -> list[Path]:
    """Find likely user config/cache/data directories associated with an app."""
    h = (home or Path.home()).resolve()
    candidates: list[Path] = []
    seen: set[Path] = set()

    def add_if_exists(p: Path) -> None:
        if not p.exists() or p.is_symlink():
            return
        if is_protected_path(p, home=h):
            return
        try:
            res = p.resolve()
        except OSError:
            res = p
        if res not in seen:
            seen.add(res)
            candidates.append(p)

    if app.source == "flatpak":
        add_if_exists(h / ".var" / "app" / app.app_id)
        return candidates

    # Build clean candidate slugs (avoid matching tiny generic names like "go" or "fd")
    raw_names = {app.app_id, app.name}
    slugs: set[str] = set()
    for raw in raw_names:
        base = raw.strip()
        for suffix in ("-bin", "-git", "-appimage", "-desktop"):
            if base.lower().endswith(suffix):
                base = base[: -len(suffix)]
        if len(base) >= 3:
            slugs.add(base)
            slugs.add(base.lower())

    search_roots = [
        xdg_config_home() if home is None else h / ".config",
        xdg_cache_home() if home is None else h / ".cache",
        xdg_data_home() if home is None else h / ".local" / "share",
    ]
    for root in search_roots:
        if not root.is_dir():
            continue
        for slug in slugs:
            add_if_exists(root / slug)

    # For AppImages, also check matching .desktop entries referencing the file path
    if app.source == "appimage" and app.file_path is not None:
        desktop_dir = (xdg_data_home() if home is None else h / ".local" / "share") / "applications"
        if desktop_dir.is_dir():
            target_str = str(app.file_path)
            for df in desktop_dir.glob("*.desktop"):
                try:
                    content = df.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if target_str in content:
                    add_if_exists(df)

    return candidates


def uninstall_apps(
    apps: list[InstalledApp],
    *,
    purge_data: bool = False,
    dry_run: bool = False,
    force: bool = False,
    mode: DeletionMode = "trash",
    interactive: bool = True,
    home: Path | None = None,
) -> UninstallOutcome:
    """Safely uninstall one or more applications across Pacman/AUR/Orphan, Flatpak, and AppImage."""
    outcome = UninstallOutcome()

    allowed: list[InstalledApp] = []
    for app in apps:
        if app.protected and not force:
            outcome.skipped.append((app.app_id, app.protected_reason or "受保护的核心软件包"))
            continue
        allowed.append(app)

    if not allowed:
        return outcome

    # 1. Batch Pacman / AUR / Orphan packages into one `sudo pacman -Rns` call
    pacman_group = [a for a in allowed if a.source in ("pacman", "aur", "orphan")]
    if pacman_group:
        pkg_names = [a.app_id for a in pacman_group]
        cmd = ["sudo", "pacman", "-Rns", *pkg_names] if os.geteuid() != 0 else ["pacman", "-Rns", *pkg_names]
        if dry_run:
            outcome.succeeded.extend(pkg_names)
            outcome.estimated_freed_bytes += sum(a.size_bytes for a in pacman_group)
        else:
            if interactive:
                print(f"\n>>> 执行卸载命令: {' '.join(cmd)}")
                proc = subprocess.run(cmd, check=False)
            else:
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode == 0:
                outcome.succeeded.extend(pkg_names)
                outcome.estimated_freed_bytes += sum(a.size_bytes for a in pacman_group)
            else:
                err = "" if interactive else (proc.stderr or proc.stdout).strip()
                msg = err or f"pacman 退出码 {proc.returncode}"
                for name in pkg_names:
                    outcome.failed.append((name, msg))

    # 2. Flatpak apps
    for app in [a for a in allowed if a.source == "flatpak"]:
        cmd = ["flatpak", "uninstall", "-y"]
        if purge_data:
            cmd.append("--delete-data")
        cmd.append(app.app_id)
        if dry_run:
            outcome.succeeded.append(app.app_id)
            outcome.estimated_freed_bytes += app.size_bytes
            continue
        if interactive:
            print(f"\n>>> 执行卸载命令: {' '.join(cmd)}")
            proc = subprocess.run(cmd, check=False)
        else:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            outcome.succeeded.append(app.app_id)
            outcome.estimated_freed_bytes += app.size_bytes
        else:
            err = "" if interactive else (proc.stderr or proc.stdout).strip()
            outcome.failed.append((app.app_id, err or f"flatpak 退出码 {proc.returncode}"))

    # 3. Standalone AppImage files
    for app in [a for a in allowed if a.source == "appimage"]:
        if app.file_path is None or not app.file_path.exists():
            outcome.skipped.append((app.app_id, "AppImage 文件不存在"))
            continue
        if dry_run:
            outcome.succeeded.append(app.app_id)
            outcome.estimated_freed_bytes += app.size_bytes
            continue
        try:
            if mode == "trash":
                move_to_trash(app.file_path)
            else:
                delete_permanently(app.file_path)
            outcome.succeeded.append(app.app_id)
            outcome.estimated_freed_bytes += app.size_bytes
        except Exception as exc:
            outcome.failed.append((app.app_id, str(exc)))

    # 4. Optional leftover user data cleanup for successfully uninstalled apps
    if purge_data:
        succeeded_set = set(outcome.succeeded)
        for app in allowed:
            if app.app_id not in succeeded_set:
                continue
            for leftover in find_leftover_paths(app, home=home):
                if dry_run:
                    outcome.purged_paths.append(leftover)
                    outcome.estimated_freed_bytes += get_path_size(leftover)
                    continue
                try:
                    sz = get_path_size(leftover)
                    if mode == "trash":
                        move_to_trash(leftover)
                    else:
                        delete_permanently(leftover)
                    outcome.purged_paths.append(leftover)
                    outcome.estimated_freed_bytes += sz
                except Exception as exc:
                    outcome.failed.append((str(leftover), f"残留数据清理失败: {exc}"))

    return outcome
