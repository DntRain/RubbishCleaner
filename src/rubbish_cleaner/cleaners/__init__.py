"""Cleaner plugin registry."""

from __future__ import annotations

from pathlib import Path

from ..config import AppConfig
from .base import BaseCleaner
from .build_artifacts import BuildArtifactsCleaner
from .dev_cache import DevCacheCleaner
from .installers import InstallersCleaner
from .large_files import LargeFilesCleaner
from .system_cache import SystemCacheCleaner

CLEANER_CLASSES: dict[str, type[BaseCleaner]] = {
    "system_cache": SystemCacheCleaner,
    "installers": InstallersCleaner,
    "dev_cache": DevCacheCleaner,
    "build_artifacts": BuildArtifactsCleaner,
    "large_files": LargeFilesCleaner,
}


def build_cleaners(
    config: AppConfig,
    selected_categories: list[str] | None = None,
    now: float | None = None,
    home: Path | None = None,
    *,
    include_manual_only: bool = True,
) -> list[BaseCleaner]:
    """Instantiate enabled cleaners, optionally filtered by category name."""
    if selected_categories:
        unknown = [c for c in selected_categories if c not in CLEANER_CLASSES]
        if unknown:
            valid = ", ".join(CLEANER_CLASSES)
            raise ValueError(f"Unknown category: {', '.join(unknown)}. Valid: {valid}")
        names = selected_categories
    else:
        names = list(CLEANER_CLASSES.keys())

    cleaners: list[BaseCleaner] = []
    for name in names:
        cleaner = CLEANER_CLASSES[name](config=config, now=now, home=home)
        if selected_categories:
            cleaners.append(cleaner)
        elif cleaner.is_enabled():
            if not include_manual_only and cleaner.is_manual_only():
                continue
            cleaners.append(cleaner)
    return cleaners
