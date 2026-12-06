"""System, user cache, Trash, /tmp, and Arch AUR cache cleaner."""

from __future__ import annotations

import os
import shutil
import stat
from datetime import datetime
from pathlib import Path

from ..models import CleanCandidate
from ..safety import (
    get_age_days,
    get_latest_mtime,
    get_path_size,
    is_protected_path,
    is_whitelisted,
)
from .base import BaseCleaner

# Sensitive or runtime-critical /tmp entry prefixes to never touch.
_TMP_SKIP_PREFIXES = (
    ".X11-unix",
    ".ICE-unix",
    ".XIM-unix",
    ".font-unix",
    ".Test-unix",
    "systemd-private-",
    "ssh-",
    "tmux-",
    "wayland-",
    "pulse-",
    "pipewire-",
    "dbus-",
    "gpg-",
    "fcitx-",
    "ibus-",
    "snap-private-tmp",
)


def _read_trashinfo_age_days(info_path: Path, now: float) -> float | None:
    """Parse DeletionDate from a .trashinfo file if present."""
    if not info_path.is_file():
        return None
    try:
        for line in info_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("DeletionDate="):
                raw = line.split("=", 1)[1].strip()
                dt = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S")
                return max(0.0, (now - dt.timestamp()) / 86400.0)
    except (OSError, ValueError):
        return None
    return None


class SystemCacheCleaner(BaseCleaner):
    category = "system_cache"

    def is_enabled(self) -> bool:
        return self.config.system_cache.enabled

    def scan(self) -> list[CleanCandidate]:
        cfg = self.config.system_cache
        whitelist = self.config.general.whitelist
        candidates: list[CleanCandidate] = []

        if cfg.clean_user_cache:
            candidates.extend(self._scan_user_cache(whitelist))

        if cfg.clean_thumbnails:
            candidates.extend(self._scan_thumbnails(whitelist))

        if cfg.clean_trash:
            candidates.extend(self._scan_trash(whitelist))

        if cfg.clean_tmp:
            candidates.extend(self._scan_tmp(whitelist))

        if cfg.clean_aur_cache:
            candidates.extend(self._scan_aur_cache(whitelist))

        if cfg.vacuum_user_journal and shutil.which("journalctl"):
            candidates.append(
                CleanCandidate(
                    category=self.category,
                    rule="user_journal",
                    path=Path("/run/log/journal"),
                    size_bytes=0,
                    age_days=0.0,
                    reason=f"Vacuum user systemd journal older than {cfg.journal_vacuum_time}",
                    action="command",
                    command=["journalctl", "--user", f"--vacuum-time={cfg.journal_vacuum_time}"],
                )
            )

        if cfg.run_paccache and shutil.which("paccache"):
            candidates.append(
                CleanCandidate(
                    category=self.category,
                    rule="pacman_cache",
                    path=Path("/var/cache/pacman/pkg"),
                    size_bytes=0,
                    age_days=0.0,
                    reason=f"Run paccache keeping {cfg.paccache_keep} versions",
                    action="command",
                    command=["paccache", f"-rk{cfg.paccache_keep}"],
                )
            )

        candidates.sort(key=lambda c: c.size_bytes, reverse=True)
        return candidates

    def _scan_user_cache(self, whitelist: list[str]) -> list[CleanCandidate]:
        cfg = self.config.system_cache
        cache_dir = cfg.user_cache_dir
        if not cache_dir.is_dir():
            return []

        excludes = set(cfg.user_cache_excludes)
        results: list[CleanCandidate] = []
        try:
            entries = sorted(cache_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return []

        for entry in entries:
            if entry.name.startswith(".") or entry.name in excludes:
                continue
            if is_protected_path(entry, home=self.home) or is_whitelisted(entry, whitelist):
                continue
            latest = get_latest_mtime(entry)
            age_days = max(0.0, (self.now - latest) / 86400.0)
            if age_days < cfg.user_cache_min_age_days:
                continue
            size = get_path_size(entry)
            if size == 0:
                continue
            results.append(
                CleanCandidate(
                    category=self.category,
                    rule="user_cache",
                    path=entry,
                    size_bytes=size,
                    age_days=age_days,
                    reason=f"~/.cache entry idle for {age_days:.1f}d (>= {cfg.user_cache_min_age_days}d)",
                    action=self.config.general.mode,
                    is_dir=entry.is_dir() and not entry.is_symlink(),
                )
            )
        return results

    def _scan_thumbnails(self, whitelist: list[str]) -> list[CleanCandidate]:
        cfg = self.config.system_cache
        thumb_dir = cfg.user_cache_dir / "thumbnails"
        if not thumb_dir.is_dir():
            return []

        results: list[CleanCandidate] = []
        for root, _dirs, files in os.walk(thumb_dir, followlinks=False):
            root_path = Path(root)
            for fname in files:
                fpath = root_path / fname
                if is_protected_path(fpath, home=self.home) or is_whitelisted(fpath, whitelist):
                    continue
                age_days = get_age_days(fpath, now=self.now)
                if age_days < cfg.thumbnails_min_age_days:
                    continue
                results.append(
                    CleanCandidate(
                        category=self.category,
                        rule="thumbnails",
                        path=fpath,
                        size_bytes=get_path_size(fpath),
                        age_days=age_days,
                        reason=f"Thumbnail older than {cfg.thumbnails_min_age_days}d",
                        action=self.config.general.mode,
                        is_dir=False,
                    )
                )
        return results

    def _scan_trash(self, whitelist: list[str]) -> list[CleanCandidate]:
        cfg = self.config.system_cache
        files_dir = cfg.trash_dir / "files"
        info_dir = cfg.trash_dir / "info"
        if not files_dir.is_dir():
            return []

        results: list[CleanCandidate] = []
        try:
            entries = sorted(files_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return []

        for entry in entries:
            if is_protected_path(entry, home=self.home) or is_whitelisted(entry, whitelist):
                continue
            info_age = _read_trashinfo_age_days(info_dir / f"{entry.name}.trashinfo", self.now)
            age_days = info_age if info_age is not None else get_age_days(entry, now=self.now)
            if age_days < cfg.trash_min_age_days:
                continue
            results.append(
                CleanCandidate(
                    category=self.category,
                    rule="trash_expired",
                    path=entry,
                    size_bytes=get_path_size(entry),
                    age_days=age_days,
                    reason=f"In Trash for {age_days:.1f}d (>= {cfg.trash_min_age_days}d)",
                    action="delete",
                    is_dir=entry.is_dir() and not entry.is_symlink(),
                )
            )
        return results

    def _scan_tmp(self, whitelist: list[str]) -> list[CleanCandidate]:
        cfg = self.config.system_cache
        tmp_dir = cfg.tmp_dir
        if not tmp_dir.is_dir():
            return []

        uid = os.getuid()
        results: list[CleanCandidate] = []
        try:
            entries = sorted(tmp_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return []

        for entry in entries:
            if any(entry.name.startswith(prefix) for prefix in _TMP_SKIP_PREFIXES):
                continue
            if is_protected_path(entry, home=self.home) or is_whitelisted(entry, whitelist):
                continue
            try:
                st = entry.lstat()
            except OSError:
                continue
            # Only clean files owned by the current user
            if st.st_uid != uid:
                continue
            # Never touch sockets, FIFOs, or device nodes
            if stat.S_ISSOCK(st.st_mode) or stat.S_ISFIFO(st.st_mode) or stat.S_ISCHR(st.st_mode) or stat.S_ISBLK(st.st_mode):
                continue
            latest = get_latest_mtime(entry)
            age_days = max(0.0, (self.now - latest) / 86400.0)
            if age_days < cfg.tmp_min_age_days:
                continue
            results.append(
                CleanCandidate(
                    category=self.category,
                    rule="user_tmp",
                    path=entry,
                    size_bytes=get_path_size(entry),
                    age_days=age_days,
                    reason=f"User /tmp entry idle for {age_days:.1f}d (>= {cfg.tmp_min_age_days}d)",
                    action=self.config.general.mode,
                    is_dir=entry.is_dir() and not entry.is_symlink(),
                )
            )
        return results

    def _scan_aur_cache(self, whitelist: list[str]) -> list[CleanCandidate]:
        cfg = self.config.system_cache
        results: list[CleanCandidate] = []
        for aur_dir in cfg.aur_cache_dirs:
            if not aur_dir.is_dir():
                continue
            try:
                entries = sorted(aur_dir.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if is_protected_path(entry, home=self.home) or is_whitelisted(entry, whitelist):
                    continue
                latest = get_latest_mtime(entry)
                age_days = max(0.0, (self.now - latest) / 86400.0)
                if age_days < cfg.aur_cache_min_age_days:
                    continue
                results.append(
                    CleanCandidate(
                        category=self.category,
                        rule="aur_cache",
                        path=entry,
                        size_bytes=get_path_size(entry),
                        age_days=age_days,
                        reason=f"AUR build cache idle for {age_days:.1f}d (>= {cfg.aur_cache_min_age_days}d)",
                        action=self.config.general.mode,
                        is_dir=entry.is_dir() and not entry.is_symlink(),
                    )
                )
        return results
