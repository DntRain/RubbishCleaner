"""Terminal formatting, JSON serialization, log persistence, and desktop notifications."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TextIO

from .models import RunSummary, format_bytes

CATEGORY_LABELS = {
    "system_cache": "系统与应用缓存 (system_cache)",
    "installers": "旧安装包与归档 (installers)",
    "dev_cache": "开发包管理器缓存 (dev_cache)",
    "build_artifacts": "项目编译产物 (build_artifacts)",
    "large_files": "大文件审查 (large_files，默认仅手动清理)",
}


class _Ansi:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    CYAN = "\033[36m"


def _paint(text: str, code: str, use_color: bool) -> str:
    if not use_color:
        return text
    return f"{code}{text}{_Ansi.RESET}"


def render_summary(
    summary: RunSummary,
    stream: TextIO | None = None,
    *,
    verbose: bool = False,
    max_items_per_category: int = 30,
) -> str:
    """Format a human-readable report and optionally write it to `stream`."""
    use_color = stream is not None and hasattr(stream, "isatty") and stream.isatty()
    lines: list[str] = []

    banner_mode = "预览模式 (DRY-RUN，未做任何修改)" if summary.dry_run else f"执行模式 ({summary.mode})"
    lines.append(_paint(f"=== RubbishCleaner | {banner_mode} ===", _Ansi.BOLD + _Ansi.CYAN, use_color))
    lines.append(f"开始时间: {summary.started_at.strftime('%Y-%m-%d %H:%M:%S')}")

    if not summary.results:
        lines.append(_paint("\n没有发现符合清理条件的项目，系统很干净！", _Ansi.GREEN, use_color))
    else:
        grouped = summary.by_category()
        for cat, items in grouped.items():
            cat_bytes = sum(i.candidate.size_bytes for i in items)
            label = CATEGORY_LABELS.get(cat, cat)
            header = f"\n[{label}] {len(items)} 项，预计释放 {format_bytes(cat_bytes)}"
            lines.append(_paint(header, _Ansi.BOLD, use_color))

            limit = len(items) if verbose else max_items_per_category
            for item in items[:limit]:
                cand = item.candidate
                if item.status == "cleaned":
                    tag = _paint("CLEANED", _Ansi.GREEN, use_color)
                elif item.status == "dry_run":
                    tag = _paint("PREVIEW", _Ansi.YELLOW, use_color)
                elif item.status == "skipped":
                    tag = _paint("SKIPPED", _Ansi.DIM, use_color)
                else:
                    tag = _paint("ERROR  ", _Ansi.RED, use_color)

                size_str = format_bytes(cand.size_bytes) if cand.action != "command" else "CMD"
                target_str = " ".join(cand.command or []) if cand.action == "command" else str(cand.path)
                lines.append(f"  [{tag}] {size_str:>10}  {target_str}")
                if verbose or item.status in ("error", "skipped"):
                    detail = f" ({item.detail})" if item.detail else ""
                    lines.append(_paint(f"             原因: {cand.reason}{detail}", _Ansi.DIM, use_color))

            if len(items) > limit:
                hidden = len(items) - limit
                lines.append(_paint(f"  ... 还有 {hidden} 项未展开（使用 --verbose 查看全部）", _Ansi.DIM, use_color))

    lines.append("\n" + "-" * 60)
    if summary.dry_run:
        lines.append(
            _paint(
                f"总计发现 {summary.total_candidates} 项，预计可释放 {format_bytes(summary.total_estimated_bytes)}",
                _Ansi.BOLD + _Ansi.YELLOW,
                use_color,
            )
        )
    else:
        lines.append(
            _paint(
                f"已清理 {summary.cleaned_count}/{summary.total_candidates} 项，"
                f"释放空间 {format_bytes(summary.total_freed_bytes)} "
                f"(跳过 {summary.skipped_count}，失败 {summary.error_count})",
                _Ansi.BOLD + (_Ansi.GREEN if summary.error_count == 0 else _Ansi.YELLOW),
                use_color,
            )
        )

    text = "\n".join(lines) + "\n"
    if stream is not None:
        stream.write(text)
    return text


def write_run_log(summary: RunSummary, log_dir: Path, max_log_files: int = 30) -> Path:
    """Persist run summary as JSON and prune old log files."""
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = summary.started_at.strftime("%Y%m%d-%H%M%S")
    kind = "dryrun" if summary.dry_run else "clean"
    log_path = log_dir / f"run-{stamp}-{kind}.json"
    log_path.write_text(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    # Rotate old logs
    if max_log_files > 0:
        logs = sorted(log_dir.glob("run-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in logs[max_log_files:]:
            stale.unlink(missing_ok=True)
    return log_path


def send_notification(summary: RunSummary) -> bool:
    """Send a desktop notification via `notify-send` if available."""
    if not shutil.which("notify-send"):
        return False
    title = "RubbishCleaner 清理完成"
    if summary.dry_run:
        body = f"预览发现 {summary.total_candidates} 项，预计可释放 {format_bytes(summary.total_estimated_bytes)}"
    else:
        body = (
            f"已清理 {summary.cleaned_count} 项，释放 {format_bytes(summary.total_freed_bytes)}"
            + (f"（{summary.error_count} 项失败）" if summary.error_count else "")
        )
    try:
        subprocess.run(["notify-send", title, body], check=False, timeout=5)
        return True
    except Exception:
        return False


def format_recent_logs(log_dir: Path, limit: int = 10) -> str:
    """Read and format recent JSON run logs for the `logs` subcommand."""
    if not log_dir.is_dir():
        return f"暂无日志记录（目录不存在: {log_dir}）。\n"

    logs = sorted(log_dir.glob("run-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    if not logs:
        return f"暂无日志记录（目录为空: {log_dir}）。\n"

    lines = [f"最近 {len(logs)} 次运行记录 ({log_dir}):"]
    for log_file in logs:
        try:
            data = json.loads(log_file.read_text(encoding="utf-8"))
        except Exception:
            lines.append(f"  - {log_file.name}: [无法解析]")
            continue
        started = str(data.get("started_at", ""))[:19].replace("T", " ")
        kind = "DRY-RUN" if data.get("dry_run") else f"CLEAN({data.get('mode', '?')})"
        if data.get("dry_run"):
            detail = f"发现 {data.get('total_candidates', 0)} 项，预计 {data.get('total_estimated_human', '0 B')}"
        else:
            detail = (
                f"清理 {data.get('cleaned_count', 0)}/{data.get('total_candidates', 0)} 项，"
                f"释放 {data.get('total_freed_human', '0 B')}，失败 {data.get('error_count', 0)}"
            )
        lines.append(f"  - {started} [{kind}] {detail}")
    return "\n".join(lines) + "\n"


def print_json(summary: RunSummary, stream: TextIO = sys.stdout) -> None:
    stream.write(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2) + "\n")
