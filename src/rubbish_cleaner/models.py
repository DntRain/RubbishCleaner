"""Data models and formatting utilities for RubbishCleaner."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

ActionType = Literal["trash", "delete", "command"]
CategoryName = Literal["system_cache", "installers", "dev_cache", "build_artifacts", "large_files"]


def format_bytes(num_bytes: int) -> str:
    """Format byte counts into a human-readable string."""
    if num_bytes < 0:
        return "0 B"
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    value = float(num_bytes)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{num_bytes} B"


@dataclass
class CleanCandidate:
    """A single file or directory eligible for cleanup."""

    category: CategoryName
    rule: str
    path: Path
    size_bytes: int
    age_days: float
    reason: str
    action: ActionType = "trash"
    is_dir: bool = False
    command: list[str] | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "category": self.category,
            "rule": self.rule,
            "path": str(self.path),
            "size_bytes": self.size_bytes,
            "size_human": format_bytes(self.size_bytes),
            "age_days": round(self.age_days, 1),
            "reason": self.reason,
            "action": self.action,
            "is_dir": self.is_dir,
            "command": self.command,
        }


@dataclass
class ActionResult:
    """Result of executing (or simulating) cleanup for a single candidate."""

    candidate: CleanCandidate
    status: Literal["dry_run", "cleaned", "skipped", "error"]
    freed_bytes: int = 0
    detail: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            **self.candidate.to_dict(),
            "status": self.status,
            "freed_bytes": self.freed_bytes,
            "freed_human": format_bytes(self.freed_bytes),
            "detail": self.detail,
        }


@dataclass
class RunSummary:
    """Aggregated summary of a scan or clean run."""

    started_at: datetime
    finished_at: datetime | None = None
    dry_run: bool = True
    mode: str = "trash"
    results: list[ActionResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def total_candidates(self) -> int:
        return len(self.results)

    @property
    def total_estimated_bytes(self) -> int:
        return sum(r.candidate.size_bytes for r in self.results)

    @property
    def total_freed_bytes(self) -> int:
        return sum(r.freed_bytes for r in self.results)

    @property
    def cleaned_count(self) -> int:
        return sum(1 for r in self.results if r.status == "cleaned")

    @property
    def skipped_count(self) -> int:
        return sum(1 for r in self.results if r.status == "skipped")

    @property
    def error_count(self) -> int:
        return sum(1 for r in self.results if r.status == "error")

    def by_category(self) -> dict[str, list[ActionResult]]:
        grouped: dict[str, list[ActionResult]] = {}
        for item in self.results:
            grouped.setdefault(item.candidate.category, []).append(item)
        return grouped

    def to_dict(self) -> dict[str, object]:
        return {
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "dry_run": self.dry_run,
            "mode": self.mode,
            "total_candidates": self.total_candidates,
            "total_estimated_bytes": self.total_estimated_bytes,
            "total_estimated_human": format_bytes(self.total_estimated_bytes),
            "total_freed_bytes": self.total_freed_bytes,
            "total_freed_human": format_bytes(self.total_freed_bytes),
            "cleaned_count": self.cleaned_count,
            "skipped_count": self.skipped_count,
            "error_count": self.error_count,
            "notes": self.notes,
            "results": [r.to_dict() for r in self.results],
        }
