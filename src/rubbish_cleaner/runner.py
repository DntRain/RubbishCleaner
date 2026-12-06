"""Orchestrates scanning and executing cleanup across enabled cleaners."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .cleaners import build_cleaners
from .config import AppConfig, DeletionMode
from .models import CleanCandidate, RunSummary
from .safety import execute_candidate


def scan_all(
    config: AppConfig,
    categories: list[str] | None = None,
    now: float | None = None,
    home: Path | None = None,
    *,
    include_manual_only: bool = True,
) -> list[CleanCandidate]:
    """Run scan() on all enabled cleaners and deduplicate overlapping paths."""
    cleaners = build_cleaners(
        config,
        selected_categories=categories,
        now=now,
        home=home,
        include_manual_only=include_manual_only,
    )
    raw_candidates: list[CleanCandidate] = []
    for cleaner in cleaners:
        raw_candidates.extend(cleaner.scan())

    # Deduplicate by (action, resolved path) so two rules never double-clean the same item.
    deduped: list[CleanCandidate] = []
    seen: set[tuple[str, str]] = set()
    for cand in raw_candidates:
        if cand.action == "command":
            key = ("command", " ".join(cand.command or []))
        else:
            try:
                key = ("path", str(cand.path.resolve()))
            except OSError:
                key = ("path", str(cand.path))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(cand)
    return deduped


def run_cleanup(
    config: AppConfig,
    *,
    dry_run: bool = True,
    mode: DeletionMode | None = None,
    categories: list[str] | None = None,
    now: float | None = None,
    home: Path | None = None,
    include_manual_only: bool | None = None,
) -> RunSummary:
    """Scan and execute (or simulate) cleanup, returning a RunSummary."""
    effective_mode: DeletionMode = mode or config.general.mode
    # Safety default: show manual-only cleaners (like large_files) during dry-run/scan,
    # but exclude them from unattended automatic `clean` unless explicitly requested.
    if include_manual_only is None:
        include_manual = dry_run or bool(categories)
    else:
        include_manual = include_manual_only

    summary = RunSummary(
        started_at=datetime.now(),
        dry_run=dry_run,
        mode=effective_mode,
    )
    if not include_manual and config.large_files.enabled and not config.large_files.auto_clean:
        summary.notes.append(
            "large_files 默认仅限手动审查（TUI 或 --category large_files），本次自动清理已跳过"
        )

    candidates = scan_all(
        config,
        categories=categories,
        now=now,
        home=home,
        include_manual_only=include_manual,
    )
    for cand in candidates:
        result = execute_candidate(
            candidate=cand,
            mode=effective_mode,
            dry_run=dry_run,
            whitelist=config.general.whitelist,
            trash_dir=config.system_cache.trash_dir,
            home=home,
        )
        summary.results.append(result)

    summary.finished_at = datetime.now()
    return summary
