"""Command-line interface for RubbishCleaner."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .apps import list_installed_apps, uninstall_apps
from .cleaners import CLEANER_CLASSES
from .config import DEFAULT_CONFIG_TOML, default_config_path, load_config
from .models import format_bytes
from .reporter import (
    format_recent_logs,
    print_json,
    render_summary,
    send_notification,
    write_run_log,
)
from .runner import run_cleanup
from .systemd_timer import (
    get_timer_status,
    install_systemd_timer,
    uninstall_systemd_timer,
)
from .tui import TAB_NAME_TO_INDEX, launch_tui


def _parse_categories(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return parts or None


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rubbish-cleaner",
        description="安全、可配置的 Linux 每日垃圾文件、安装包、缓存、编译产物、大文件清理与软件卸载工具",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=False)

    def add_common_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", type=Path, default=None, help="指定配置文件路径 (TOML)")
        p.add_argument(
            "--category",
            type=str,
            default=None,
            help=f"仅运行指定类别（逗号分隔），可选: {', '.join(CLEANER_CLASSES)}",
        )
        p.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
        p.add_argument("-v", "--verbose", action="store_true", help="展示所有条目与详细原因")
        p.add_argument("--no-log", action="store_true", help="不写入运行日志文件")

    # tui
    p_tui = sub.add_parser("tui", help="启动交互式终端界面 (TUI)，支持勾选、搜索、大文件、软件卸载与加白名单")
    p_tui.add_argument("--config", type=Path, default=None, help="指定配置文件路径 (TOML)")
    p_tui.add_argument(
        "--category",
        type=str,
        default=None,
        help=f"仅加载指定类别（逗号分隔），可选: {', '.join(CLEANER_CLASSES)}",
    )
    p_tui.add_argument(
        "--tab",
        choices=tuple(TAB_NAME_TO_INDEX.keys()),
        default=None,
        help="启动后默认打开的标签页（如 large_files 或 apps）",
    )
    p_tui.add_argument(
        "--mode",
        choices=("trash", "delete"),
        default=None,
        help="覆盖配置中的删除模式（trash 移入回收站 / delete 永久删除）",
    )
    p_tui.add_argument("--no-log", action="store_true", help="不写入运行日志文件")

    # apps (software uninstaller)
    p_apps = sub.add_parser("apps", help="已安装软件查看与安全卸载（Pacman / AUR / 孤立依赖 / Flatpak / AppImage）")
    apps_sub = p_apps.add_subparsers(dest="apps_command", required=True)

    p_apps_list = apps_sub.add_parser("list", help="列出已安装软件（按占用空间降序）")
    p_apps_list.add_argument(
        "--source",
        type=str,
        default=None,
        help="来源过滤（逗号分隔）：pacman,aur,orphan,flatpak,appimage",
    )
    p_apps_list.add_argument("--search", type=str, default=None, help="按名称/描述关键词过滤")
    p_apps_list.add_argument("-n", "--limit", type=int, default=40, help="最多显示条数（默认 40，0 为全部）")
    p_apps_list.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_apps_uninstall = apps_sub.add_parser("uninstall", help="卸载指定软件（支持按名称或 ID 匹配）")
    p_apps_uninstall.add_argument("targets", nargs="+", help="要卸载的软件名称或包名/Flatpak ID")
    p_apps_uninstall.add_argument("--purge-data", action="store_true", help="同时清理匹配的用户残留配置/缓存目录")
    p_apps_uninstall.add_argument("--dry-run", action="store_true", help="仅预览卸载操作，不实际执行")
    p_apps_uninstall.add_argument("--force", action="store_true", help="允许卸载受保护的核心包（谨慎使用）")
    p_apps_uninstall.add_argument("--config", type=Path, default=None, help="指定配置文件路径 (TOML)")

    p_apps_orphans = apps_sub.add_parser("orphans", help="查看或一键清理 Arch 孤立依赖包 (pacman -Qtd)")
    p_apps_orphans.add_argument("--clean", action="store_true", help="执行 `sudo pacman -Rns` 清理所有孤立依赖")
    p_apps_orphans.add_argument("--dry-run", action="store_true", help="仅预览孤立依赖清理")

    # scan
    p_scan = sub.add_parser("scan", help="预览扫描（仅统计与展示，不删除任何文件）")
    add_common_flags(p_scan)

    # clean
    p_clean = sub.add_parser("clean", help="执行清理（默认需要交互确认，非交互场景加 --yes）")
    add_common_flags(p_clean)
    p_clean.add_argument("--dry-run", action="store_true", help="仅预览，不实际删除")
    p_clean.add_argument("-y", "--yes", action="store_true", help="跳过交互确认直接执行（适合定时任务）")
    p_clean.add_argument(
        "--mode",
        choices=("trash", "delete"),
        default=None,
        help="覆盖配置中的删除模式（trash 移入回收站 / delete 永久删除）",
    )

    # init-config
    p_init = sub.add_parser("init-config", help="生成默认配置文件 (~/.config/rubbish-cleaner/config.toml)")
    p_init.add_argument("--path", type=Path, default=None, help="自定义输出路径")
    p_init.add_argument("--force", action="store_true", help="覆盖已存在的配置文件")

    # install-timer
    p_timer = sub.add_parser("install-timer", help="生成并安装 systemd --user 每日定时器")
    p_timer.add_argument(
        "--on-calendar",
        default="*-*-* 03:30:00",
        help="systemd OnCalendar 触发规则（默认每天 03:30，例如 'daily' 或 '*-*-* 22:00:00'）",
    )
    p_timer.add_argument("--delay", default="15m", help="随机延迟 RandomizedDelaySec（默认 15m）")
    p_timer.add_argument("--config", type=Path, default=None, help="定时器运行时使用的配置文件路径")
    p_timer.add_argument("--dry-run-service", action="store_true", help="让定时任务以 --dry-run 方式运行（先观察几天）")
    p_timer.add_argument("--enable", action="store_true", help="同时运行 systemctl --user enable --now 立即启用")
    p_timer.add_argument("--unit-dir", type=Path, default=None, help="自定义 systemd unit 写入目录")

    # uninstall-timer
    p_untimer = sub.add_parser("uninstall-timer", help="停用并移除 systemd --user 定时器")
    p_untimer.add_argument("--unit-dir", type=Path, default=None, help="自定义 systemd unit 目录")

    # timer-status
    sub.add_parser("timer-status", help="查看 systemd --user 定时器状态")

    # logs
    p_logs = sub.add_parser("logs", help="查看最近的清理运行日志")
    p_logs.add_argument("--config", type=Path, default=None, help="指定配置文件路径")
    p_logs.add_argument("-n", "--limit", type=int, default=10, help="显示最近 N 条记录（默认 10）")

    return parser


def _handle_apps_command(args: argparse.Namespace) -> int:
    if args.apps_command == "list":
        sources = _parse_categories(args.source)
        apps = list_installed_apps(sources=sources)
        if args.search:
            q = args.search.lower()
            apps = [
                a
                for a in apps
                if q in a.name.lower() or q in a.app_id.lower() or q in a.description.lower()
            ]
        total_bytes = sum(a.size_bytes for a in apps)
        shown = apps if args.limit <= 0 else apps[: args.limit]
        if args.json:
            sys.stdout.write(
                json.dumps(
                    {
                        "total_count": len(apps),
                        "total_bytes": total_bytes,
                        "total_human": format_bytes(total_bytes),
                        "apps": [a.to_dict() for a in shown],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            )
            return 0
        print(f"已安装软件: {len(apps)} 个，总占用 {format_bytes(total_bytes)}")
        for app in shown:
            lock = " [核心]" if app.protected else ""
            print(f"  [{app.source:<8}] {format_bytes(app.size_bytes):>10}  {app.name}{lock}  — {app.description}")
        if len(apps) > len(shown):
            print(f"  ... 还有 {len(apps) - len(shown)} 项未展示（加 --limit 0 查看全部，或使用 rubbish-cleaner tui --tab apps）")
        return 0

    if args.apps_command == "orphans":
        orphans = list_installed_apps(sources=["orphan"])
        if not orphans:
            print("没有发现 Arch 孤立依赖包，系统很干净！")
            return 0
        total_bytes = sum(o.size_bytes for o in orphans)
        print(f"发现 {len(orphans)} 个孤立依赖包，共占用 {format_bytes(total_bytes)}:")
        for o in orphans:
            print(f"  {format_bytes(o.size_bytes):>10}  {o.name} ({o.version}) — {o.description}")
        if not args.clean:
            print("\n如需清理，运行: rubbish-cleaner apps orphans --clean")
            return 0
        outcome = uninstall_apps(orphans, dry_run=args.dry_run, interactive=True)
        tag = "预览清理" if args.dry_run else "已清理"
        print(f"{tag} {len(outcome.succeeded)} 个孤立包，预计释放 {format_bytes(outcome.estimated_freed_bytes)}。")
        return 0 if not outcome.failed else 1

    if args.apps_command == "uninstall":
        cfg = load_config(args.config)
        all_apps = list_installed_apps()
        by_id = {a.app_id.lower(): a for a in all_apps}
        by_name = {a.name.lower(): a for a in all_apps}

        matched = []
        missing = []
        for t in args.targets:
            key = t.lower()
            found = by_id.get(key) or by_name.get(key)
            if found is not None:
                matched.append(found)
            else:
                missing.append(t)

        if missing:
            print(f"未找到以下软件: {', '.join(missing)}", file=sys.stderr)
        if not matched:
            return 2

        outcome = uninstall_apps(
            matched,
            purge_data=args.purge_data,
            dry_run=args.dry_run,
            force=args.force,
            mode=cfg.general.mode,
            interactive=True,
        )
        prefix = "[DRY-RUN] " if args.dry_run else ""
        print(
            f"{prefix}成功: {len(outcome.succeeded)}，跳过: {len(outcome.skipped)}，"
            f"失败: {len(outcome.failed)}，预计释放: {format_bytes(outcome.estimated_freed_bytes)}"
        )
        for name, reason in outcome.skipped:
            print(f"  [跳过] {name}: {reason}")
        for name, reason in outcome.failed:
            print(f"  [失败] {name}: {reason}")
        if outcome.purged_paths:
            print(f"  [残留数据] {len(outcome.purged_paths)} 处: {', '.join(str(p) for p in outcome.purged_paths)}")
        return 0 if not outcome.failed else 1

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command is None:
            if sys.stdin.isatty() and sys.stdout.isatty():
                cfg = load_config(None)
                return launch_tui(cfg)
            parser.print_help()
            return 0

        if args.command == "tui":
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                print("错误: TUI 需要在交互式终端中运行。", file=sys.stderr)
                return 2
            cfg = load_config(args.config)
            categories = _parse_categories(args.category)
            return launch_tui(
                cfg,
                mode=args.mode,
                categories=categories,
                initial_tab=args.tab,
                no_log=args.no_log,
            )

        if args.command == "apps":
            return _handle_apps_command(args)

        if args.command == "init-config":
            dest = (args.path or default_config_path()).expanduser()
            if dest.exists() and not args.force:
                print(f"配置文件已存在: {dest}（如需覆盖请加 --force）", file=sys.stderr)
                return 1
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
            print(f"已生成默认配置文件: {dest}")
            return 0

        if args.command == "install-timer":
            service_path, timer_path, msg = install_systemd_timer(
                unit_dir=args.unit_dir,
                on_calendar=args.on_calendar,
                randomized_delay=args.delay,
                config_path=args.config,
                dry_run_service=args.dry_run_service,
                enable=args.enable,
            )
            print(f"Service: {service_path}")
            print(f"Timer:   {timer_path}")
            print(msg)
            return 0

        if args.command == "uninstall-timer":
            print(uninstall_systemd_timer(unit_dir=args.unit_dir))
            return 0

        if args.command == "timer-status":
            print(get_timer_status())
            return 0

        if args.command == "logs":
            cfg = load_config(args.config)
            sys.stdout.write(format_recent_logs(cfg.general.log_dir, limit=args.limit))
            return 0

        # scan or clean
        cfg = load_config(args.config)
        categories = _parse_categories(args.category)

        if args.command == "scan":
            summary = run_cleanup(cfg, dry_run=True, categories=categories)
            if args.json:
                print_json(summary)
            else:
                render_summary(summary, stream=sys.stdout, verbose=args.verbose)
            if not args.no_log:
                write_run_log(summary, cfg.general.log_dir, cfg.general.max_log_files)
            return 0

        if args.command == "clean":
            effective_mode = args.mode or cfg.general.mode
            if args.dry_run:
                summary = run_cleanup(cfg, dry_run=True, mode=effective_mode, categories=categories)
            else:
                if not args.yes:
                    preview = run_cleanup(
                        cfg,
                        dry_run=True,
                        mode=effective_mode,
                        categories=categories,
                        include_manual_only=bool(categories),
                    )
                    if not preview.results:
                        if args.json:
                            print_json(preview)
                        else:
                            render_summary(preview, stream=sys.stdout, verbose=args.verbose)
                        return 0
                    if not sys.stdin.isatty():
                        print("非交互模式下请使用 --yes 确认执行清理，或使用 --dry-run 预览。", file=sys.stderr)
                        return 2
                    render_summary(preview, stream=sys.stdout, verbose=args.verbose)
                    answer = input(f"\n确认以 [{effective_mode}] 模式执行以上清理？[y/N] ").strip().lower()
                    if answer not in ("y", "yes"):
                        print("已取消清理。")
                        return 0

                summary = run_cleanup(cfg, dry_run=False, mode=effective_mode, categories=categories)

            if args.json:
                print_json(summary)
            else:
                render_summary(summary, stream=sys.stdout, verbose=args.verbose)

            if not args.no_log:
                log_path = write_run_log(summary, cfg.general.log_dir, cfg.general.max_log_files)
                if not args.json:
                    print(f"日志已保存: {log_path}")

            if cfg.general.notify and not summary.dry_run:
                send_notification(summary)

            return 0 if summary.error_count == 0 else 1

    except (FileNotFoundError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已中断。", file=sys.stderr)
        return 130

    return 0
