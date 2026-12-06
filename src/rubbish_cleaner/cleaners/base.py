"""Base interface for RubbishCleaner cleaner plugins."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from pathlib import Path

from ..config import AppConfig
from ..models import CategoryName, CleanCandidate


class BaseCleaner(ABC):
    """Abstract base class for all cleaner modules."""

    category: CategoryName

    def __init__(self, config: AppConfig, now: float | None = None, home: Path | None = None) -> None:
        self.config = config
        self.now = time.time() if now is None else now
        self.home = (home or Path.home()).resolve()

    @abstractmethod
    def is_enabled(self) -> bool:
        """Return True if this cleaner is enabled in configuration."""

    def is_manual_only(self) -> bool:
        """Return True if this cleaner should be skipped during unattended auto-clean."""
        return False

    @abstractmethod
    def scan(self) -> list[CleanCandidate]:
        """Scan for cleanup candidates without modifying the filesystem."""
