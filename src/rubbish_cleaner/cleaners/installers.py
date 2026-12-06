"""Old installers and archive files cleaner (e.g., ~/Downloads)."""

from __future__ import annotations

import os
from pathlib import Path

from ..models import CleanCandidate
from ..safety import get_age_days, get_path_size, is_protected_path, is_whitelisted
from .base import BaseCleaner


def _match_extension(filename: str, extensions: list[str]) -> str | None:
    """Return matching extension (longest compound match first, case-insensitive)."""
    lower = filename.lower()
    for ext in sorted(extensions, key=len, reverse=True):
        normalized = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        if lower.endswith(normalized):
            return ext
    return None


class InstallersCleaner(BaseCleaner):
    category = "installers"

    def is_enabled(self) -> bool:
        return self.config.installers.enabled

    def scan(self) -> list[CleanCandidate]:
        cfg = self.config.installers
        whitelist = self.config.general.whitelist
        candidates: list[CleanCandidate] = []
        seen: set[Path] = set()

        for base_dir in cfg.directories:
            if not base_dir.is_dir():
                continue
            self._walk_dir(base_dir, base_dir, 1, cfg.max_depth, whitelist, seen, candidates)

        candidates.sort(key=lambda c: c.size_bytes, reverse=True)
        return candidates

    def _walk_dir(
        self,
        root: Path,
        current: Path,
        depth: int,
        max_depth: int,
        whitelist: list[str],
        seen: set[Path],
        out: list[CleanCandidate],
    ) -> None:
        cfg = self.config.installers
        try:
            with os.scandir(current) as entries:
                items = list(entries)
        except OSError:
            return

        for entry in items:
            path = Path(entry.path)
            if entry.is_symlink():
                continue
            if is_protected_path(path, home=self.home) or is_whitelisted(path, whitelist):
                continue

            if entry.is_dir(follow_symlinks=False):
                if depth < max_depth:
                    self._walk_dir(root, path, depth + 1, max_depth, whitelist, seen, out)
                continue

            if not entry.is_file(follow_symlinks=False):
                continue

            matched_ext = _match_extension(entry.name, cfg.extensions)
            if not matched_ext:
                continue

            age_days = get_age_days(path, now=self.now)
            if age_days < cfg.min_age_days:
                continue

            size = get_path_size(path)
            if size < cfg.min_size_bytes:
                continue

            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)

            out.append(
                CleanCandidate(
                    category=self.category,
                    rule="old_installer",
                    path=path,
                    size_bytes=size,
                    age_days=age_days,
                    reason=f"Installer/archive ({matched_ext}) idle for {age_days:.1f}d (>= {cfg.min_age_days}d)",
                    action=self.config.general.mode,
                    is_dir=False,
                )
            )
