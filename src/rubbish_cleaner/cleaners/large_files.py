"""Large file scanner and cleaner (manual review by default for safety)."""

from __future__ import annotations

import os
from pathlib import Path

from ..models import CleanCandidate, format_bytes
from ..safety import get_age_days, is_protected_path, is_whitelisted
from .base import BaseCleaner


class LargeFilesCleaner(BaseCleaner):
    category = "large_files"

    def is_enabled(self) -> bool:
        return self.config.large_files.enabled

    def is_manual_only(self) -> bool:
        return not self.config.large_files.auto_clean

    def scan(self) -> list[CleanCandidate]:
        cfg = self.config.large_files
        whitelist = self.config.general.whitelist
        min_bytes = max(1, cfg.min_size_mb) * 1024 * 1024
        excludes = set(cfg.exclude_dir_names)

        candidates: list[CleanCandidate] = []
        seen: set[Path] = set()

        for base_dir in cfg.directories:
            if not base_dir.is_dir():
                continue
            self._walk(base_dir, 0, cfg.max_depth, min_bytes, excludes, whitelist, seen, candidates)

        candidates.sort(key=lambda c: c.size_bytes, reverse=True)
        if cfg.max_results > 0:
            candidates = candidates[: cfg.max_results]
        return candidates

    def _walk(
        self,
        current: Path,
        depth: int,
        max_depth: int,
        min_bytes: int,
        excludes: set[str],
        whitelist: list[str],
        seen: set[Path],
        out: list[CleanCandidate],
    ) -> None:
        if depth > max_depth:
            return
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            return

        min_age = self.config.large_files.min_age_days
        for entry in entries:
            if entry.is_symlink():
                continue
            path = Path(entry.path)

            if entry.is_dir(follow_symlinks=False):
                if entry.name in excludes:
                    continue
                if is_whitelisted(path, whitelist):
                    continue
                if depth < max_depth:
                    self._walk(path, depth + 1, max_depth, min_bytes, excludes, whitelist, seen, out)
                continue

            if not entry.is_file(follow_symlinks=False):
                continue

            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue

            if st.st_size < min_bytes:
                continue

            if is_protected_path(path, home=self.home) or is_whitelisted(path, whitelist):
                continue

            age_days = get_age_days(path, now=self.now)
            if age_days < min_age:
                continue

            try:
                resolved = path.resolve()
            except OSError:
                resolved = path
            if resolved in seen:
                continue
            seen.add(resolved)

            out.append(
                CleanCandidate(
                    category=self.category,
                    rule="large_file",
                    path=path,
                    size_bytes=st.st_size,
                    age_days=age_days,
                    reason=(
                        f"Large file ({format_bytes(st.st_size)} >= {self.config.large_files.min_size_mb} MiB, "
                        f"idle {age_days:.1f}d)"
                    ),
                    action=self.config.general.mode,
                    is_dir=False,
                )
            )
