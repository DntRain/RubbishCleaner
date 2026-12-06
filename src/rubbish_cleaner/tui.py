"""Interactive curses-based Terminal User Interface (TUI) for RubbishCleaner."""

from __future__ import annotations

import curses
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from .apps import InstalledApp, list_installed_apps, uninstall_apps
from .config import AppConfig, DeletionMode, append_to_whitelist
from .models import ActionResult, CleanCandidate, RunSummary, format_bytes
from .reporter import send_notification, write_run_log
from .runner import scan_all
from .safety import execute_candidate

SortField = Literal["size", "age", "path"]
AppSortField = Literal["size", "name"]

# Tabs: (tab_key, label)
# "all_junk" = everyday junk (excludes large_files so selecting all in tab 1 stays extra safe)
TAB_DEFS: list[tuple[str, str]] = [
    ("all_junk", "全部清理"),
    ("system_cache", "系统缓存"),
    ("installers", "旧安装包"),
    ("dev_cache", "开发缓存"),
    ("build_artifacts", "编译产物"),
    ("large_files", "大文件"),
    ("apps", "软件卸载"),
]

TAB_NAME_TO_INDEX: dict[str, int] = {key: idx for idx, (key, _) in enumerate(TAB_DEFS)}

CATEGORY_BADGES = {
    "system_cache": "缓存",
    "installers": "安装",
    "dev_cache": "开发",
    "build_artifacts": "编译",
    "large_files": "大件",
}

APP_SOURCE_BADGES = {
    "pacman": "PAC",
    "aur": "AUR",
    "orphan": "孤立",
    "flatpak": "FPK",
    "appimage": "IMG",
}

APP_SOURCE_FILTERS: list[tuple[str | None, str]] = [
    (None, "全部来源"),
    ("pacman", "Pacman"),
    ("aur", "AUR"),
    ("flatpak", "Flatpak"),
    ("appimage", "AppImage"),
    ("orphan", "孤立依赖"),
]

SORT_LABELS = {
    "size": "大小↓",
    "age": "闲置天数↓",
    "path": "路径↑",
}

APP_SORT_LABELS = {
    "size": "大小↓",
    "name": "名称↑",
}


def display_width(text: str) -> int:
    """Calculate terminal column width accounting for East Asian wide characters."""
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        ea = unicodedata.east_asian_width(ch)
        width += 2 if ea in ("W", "F") else 1
    return width


def truncate_display(text: str, max_width: int, ellipsis: str = "…") -> str:
    """Truncate text so its terminal display width does not exceed `max_width`."""
    if max_width <= 0:
        return ""
    if display_width(text) <= max_width:
        return text
    ell_w = display_width(ellipsis)
    if max_width <= ell_w:
        return "." * max_width
    target = max_width - ell_w
    out: list[str] = []
    cur = 0
    for ch in text:
        ch_w = 0 if unicodedata.combining(ch) else (2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
        if cur + ch_w > target:
            break
        out.append(ch)
        cur += ch_w
    return "".join(out) + ellipsis


def pad_display(text: str, width: int) -> str:
    """Truncate or right-pad `text` to exactly `width` terminal columns."""
    clipped = truncate_display(text, width)
    rem = width - display_width(clipped)
    return clipped + (" " * max(0, rem))


def shorten_home(path: Path, home: Path | None = None) -> str:
    """Replace home directory prefix with `~` for concise display."""
    home_str = str((home or Path.home()).resolve())
    path_str = str(path)
    if path_str == home_str:
        return "~"
    if path_str.startswith(home_str + "/"):
        return "~" + path_str[len(home_str) :]
    return path_str


def candidate_key(cand: CleanCandidate) -> str:
    if cand.action == "command":
        return "cmd:" + " ".join(cand.command or [])
    return f"{cand.category}:{cand.path}"


@dataclass
class TuiState:
    """Pure state container for the TUI (separated for easy unit testing)."""

    config: AppConfig
    mode: DeletionMode
    categories_filter: list[str] | None = None
    candidates: list[CleanCandidate] = field(default_factory=list)
    selected: set[str] = field(default_factory=set)
    apps: list[InstalledApp] = field(default_factory=list)
    apps_loaded: bool = False
    selected_apps: set[str] = field(default_factory=set)
    app_source_filter_idx: int = 0
    app_sort_by: AppSortField = "size"
    active_tab: int = 0
    cursor: int = 0
    scroll_offset: int = 0
    search_query: str = ""
    sort_by: SortField = "size"
    status_message: str = "按 Space 勾选，a 全选当前页，w 加白名单，1-7 切换分类(6大文件/7软件卸载)，Enter 执行，q 退出"

    @property
    def active_tab_key(self) -> str:
        return TAB_DEFS[self.active_tab][0]

    @property
    def is_apps_tab(self) -> bool:
        return self.active_tab_key == "apps"

    def visible_candidates(self) -> list[CleanCandidate]:
        tab_key = self.active_tab_key
        if tab_key == "apps":
            return []
        query = self.search_query.strip().lower()
        items = [
            c
            for c in self.candidates
            if (
                (tab_key == "all_junk" and c.category != "large_files")
                or (tab_key != "all_junk" and c.category == tab_key)
            )
            and (
                not query
                or query in str(c.path).lower()
                or query in c.rule.lower()
                or query in c.reason.lower()
            )
        ]
        if self.sort_by == "size":
            items.sort(key=lambda c: (-c.size_bytes, -c.age_days, str(c.path)))
        elif self.sort_by == "age":
            items.sort(key=lambda c: (-c.age_days, -c.size_bytes, str(c.path)))
        else:
            items.sort(key=lambda c: str(c.path).lower())
        return items

    def visible_apps(self) -> list[InstalledApp]:
        source_filter = APP_SOURCE_FILTERS[self.app_source_filter_idx][0]
        query = self.search_query.strip().lower()
        items = [
            a
            for a in self.apps
            if (source_filter is None or a.source == source_filter)
            and (
                not query
                or query in a.name.lower()
                or query in a.app_id.lower()
                or query in a.description.lower()
            )
        ]
        if self.app_sort_by == "size":
            items.sort(key=lambda a: (-a.size_bytes, a.name.lower()))
        else:
            items.sort(key=lambda a: a.name.lower())
        return items

    def clamp_cursor(self, visible_len: int, list_height: int) -> None:
        if visible_len <= 0:
            self.cursor = 0
            self.scroll_offset = 0
            return
        self.cursor = max(0, min(self.cursor, visible_len - 1))
        if list_height <= 0:
            return
        if self.cursor < self.scroll_offset:
            self.scroll_offset = self.cursor
        elif self.cursor >= self.scroll_offset + list_height:
            self.scroll_offset = self.cursor - list_height + 1
        max_offset = max(0, visible_len - list_height)
        self.scroll_offset = max(0, min(self.scroll_offset, max_offset))

    def toggle_current(self) -> None:
        if self.is_apps_tab:
            vis = self.visible_apps()
            if not vis or self.cursor >= len(vis):
                return
            app = vis[self.cursor]
            if app.protected:
                self.status_message = f"已锁定，不可勾选: {app.name} ({app.protected_reason})"
                return
            key = app.unique_key
            if key in self.selected_apps:
                self.selected_apps.remove(key)
            else:
                self.selected_apps.add(key)
            return

        vis_c = self.visible_candidates()
        if not vis_c or self.cursor >= len(vis_c):
            return
        key = candidate_key(vis_c[self.cursor])
        if key in self.selected:
            self.selected.remove(key)
        else:
            self.selected.add(key)

    def toggle_all_visible(self) -> None:
        if self.is_apps_tab:
            # For safety, only allow bulk-selecting orphan dependencies in apps tab
            source_filter = APP_SOURCE_FILTERS[self.app_source_filter_idx][0]
            if source_filter != "orphan":
                self.status_message = "为防误卸载，软件页仅在“孤立依赖”过滤视图下支持全选（请按 f 切换或用 Space 逐个勾选）"
                return
            vis_a = [a for a in self.visible_apps() if not a.protected]
            keys = [a.unique_key for a in vis_a]
            if keys and all(k in self.selected_apps for k in keys):
                for k in keys:
                    self.selected_apps.discard(k)
                self.status_message = f"已取消勾选 {len(keys)} 个孤立依赖"
            else:
                self.selected_apps.update(keys)
                self.status_message = f"已勾选 {len(keys)} 个孤立依赖"
            return

        vis = self.visible_candidates()
        if not vis:
            return
        keys = [candidate_key(c) for c in vis]
        if all(k in self.selected for k in keys):
            for k in keys:
                self.selected.discard(k)
            self.status_message = f"已取消勾选当前视图的 {len(keys)} 项"
        else:
            self.selected.update(keys)
            self.status_message = f"已勾选当前视图的 {len(keys)} 项"

    def invert_visible(self) -> None:
        if self.is_apps_tab:
            self.status_message = "软件卸载页不支持反选，请使用 Space 逐个勾选"
            return
        vis = self.visible_candidates()
        for c in vis:
            k = candidate_key(c)
            if k in self.selected:
                self.selected.remove(k)
            else:
                self.selected.add(k)
        self.status_message = f"已反选当前视图的 {len(vis)} 项"

    def cycle_sort(self) -> None:
        if self.is_apps_tab:
            self.app_sort_by = "name" if self.app_sort_by == "size" else "size"
            self.status_message = f"软件排序切换为: {APP_SORT_LABELS[self.app_sort_by]}"
            return
        order: tuple[SortField, ...] = ("size", "age", "path")
        idx = (order.index(self.sort_by) + 1) % len(order)
        self.sort_by = order[idx]
        self.status_message = f"排序切换为: {SORT_LABELS[self.sort_by]}"

    def cycle_app_source_filter(self) -> None:
        self.app_source_filter_idx = (self.app_source_filter_idx + 1) % len(APP_SOURCE_FILTERS)
        self.cursor = 0
        self.scroll_offset = 0
        label = APP_SOURCE_FILTERS[self.app_source_filter_idx][1]
        self.status_message = f"软件来源过滤: {label}"

    def toggle_mode(self) -> None:
        self.mode = "delete" if self.mode == "trash" else "trash"
        label = "永久删除 (delete)" if self.mode == "delete" else "移入回收站 (trash)"
        self.status_message = f"删除模式已切换为: {label}"

    def selected_candidates(self) -> list[CleanCandidate]:
        return [c for c in self.candidates if candidate_key(c) in self.selected]

    def selected_stats(self) -> tuple[int, int]:
        items = self.selected_candidates()
        return len(items), sum(c.size_bytes for c in items)

    def selected_app_objects(self) -> list[InstalledApp]:
        return [a for a in self.apps if a.unique_key in self.selected_apps]

    def selected_apps_stats(self) -> tuple[int, int]:
        items = self.selected_app_objects()
        return len(items), sum(a.size_bytes for a in items)

    def tab_stats(self, tab_key: str) -> tuple[int, int]:
        if tab_key == "apps":
            return len(self.apps), sum(a.size_bytes for a in self.apps)
        if tab_key == "all_junk":
            items = [c for c in self.candidates if c.category != "large_files"]
        else:
            items = [c for c in self.candidates if c.category == tab_key]
        return len(items), sum(c.size_bytes for c in items)


def _safe_addstr(win: curses.window, y: int, x: int, text: str, attr: int = 0) -> None:
    max_y, max_x = win.getmaxyx()
    if y < 0 or y >= max_y or x < 0 or x >= max_x:
        return
    avail = max_x - x - (1 if y == max_y - 1 else 0)
    if avail <= 0:
        return
    clipped = truncate_display(text, avail)
    try:
        win.addstr(y, x, clipped, attr)
    except curses.error:
        pass


def _draw_modal(
    stdscr: curses.window,
    title: str,
    body_lines: list[str],
    footer: str,
    border_attr: int,
    title_attr: int,
) -> None:
    max_y, max_x = stdscr.getmaxyx()
    box_w = min(max_x - 4, max(44, max((display_width(l) for l in [title, footer, *body_lines]), default=40) + 6))
    box_h = min(max_y - 2, len(body_lines) + 6)
    if box_w < 20 or box_h < 5:
        return
    top = max(0, (max_y - box_h) // 2)
    left = max(0, (max_x - box_w) // 2)

    inner_w = box_w - 2
    _safe_addstr(stdscr, top, left, "┌" + "─" * inner_w + "┐", border_attr)
    _safe_addstr(stdscr, top + 1, left, "│" + pad_display(" " + title, inner_w) + "│", title_attr)
    _safe_addstr(stdscr, top + 2, left, "├" + "─" * inner_w + "┤", border_attr)

    visible_body = body_lines[: box_h - 5]
    for i, line in enumerate(visible_body):
        _safe_addstr(stdscr, top + 3 + i, left, "│" + pad_display(" " + line, inner_w) + "│", curses.A_NORMAL)

    footer_y = top + box_h - 2
    _safe_addstr(stdscr, footer_y, left, "│" + pad_display(" " + footer, inner_w) + "│", curses.A_BOLD)
    _safe_addstr(stdscr, top + box_h - 1, left, "└" + "─" * inner_w + "┘", border_attr)


class RubbishCleanerTui:
    """Curses application controller for RubbishCleaner."""

    def __init__(
        self,
        config: AppConfig,
        *,
        mode: DeletionMode | None = None,
        categories: list[str] | None = None,
        initial_tab: str | None = None,
        no_log: bool = False,
    ) -> None:
        tab_idx = TAB_NAME_TO_INDEX.get(initial_tab or "", 0)
        self.state = TuiState(
            config=config,
            mode=mode or config.general.mode,
            categories_filter=categories,
            active_tab=tab_idx,
        )
        self.no_log = no_log
        self.home = Path.home().resolve()

    def run(self) -> int:
        curses.wrapper(self._main_loop)
        return 0

    def _init_colors(self) -> None:
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_CYAN, -1)     # Header / accents
        curses.init_pair(2, curses.COLOR_GREEN, -1)    # Trash mode / checked / success
        curses.init_pair(3, curses.COLOR_YELLOW, -1)   # Medium size / warnings
        curses.init_pair(4, curses.COLOR_RED, -1)      # Delete mode / large size / errors
        curses.init_pair(5, curses.COLOR_BLACK, curses.COLOR_CYAN)    # Active tab / highlight
        curses.init_pair(6, curses.COLOR_BLACK, curses.COLOR_WHITE)   # Selected row
        curses.init_pair(7, curses.COLOR_MAGENTA, -1)  # Badges

    def _run_with_spinner(self, stdscr: curses.window, title: str, subtitle: str, fn: object) -> tuple[object | None, Exception | None]:
        result_holder: dict[str, object] = {}

        def worker() -> None:
            try:
                assert callable(fn)
                result_holder["result"] = fn()
            except Exception as exc:
                result_holder["error"] = exc

        t = threading.Thread(target=worker, daemon=True)
        t.start()

        frames = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
        idx = 0
        stdscr.timeout(100)
        start_ts = time.monotonic()
        while t.is_alive():
            elapsed = time.monotonic() - start_ts
            stdscr.erase()
            _draw_modal(
                stdscr,
                title,
                [
                    f"{frames[idx % len(frames)]} {subtitle}",
                    f"已耗时: {elapsed:.1f}s（只读扫描，不会修改任何文件）",
                ],
                "请稍候...",
                curses.color_pair(1),
                curses.color_pair(1) | curses.A_BOLD,
            )
            stdscr.refresh()
            idx += 1
            stdscr.getch()
        stdscr.timeout(-1)

        if "error" in result_holder:
            err = result_holder["error"]
            assert isinstance(err, Exception)
            return None, err
        return result_holder.get("result"), None

    def _run_scan_with_spinner(self, stdscr: curses.window) -> None:
        items, err = self._run_with_spinner(
            stdscr,
            "RubbishCleaner 扫描中",
            "正在扫描系统缓存、旧安装包、开发缓存、编译产物与大文件...",
            lambda: scan_all(
                self.state.config,
                categories=self.state.categories_filter,
                home=self.home,
                include_manual_only=True,
            ),
        )
        if err is not None:
            self.state.status_message = f"扫描出错: {err}"
            return
        assert isinstance(items, list)
        self.state.candidates = items
        valid_keys = {candidate_key(c) for c in items}
        self.state.selected &= valid_keys
        self.state.cursor = 0
        self.state.scroll_offset = 0
        junk_cnt, junk_bytes = self.state.tab_stats("all_junk")
        lg_cnt, lg_bytes = self.state.tab_stats("large_files")
        self.state.status_message = (
            f"扫描完成：常规可清理 {junk_cnt} 项 ({format_bytes(junk_bytes)})，"
            f"大文件 {lg_cnt} 项 ({format_bytes(lg_bytes)})"
        )

    def _load_apps_with_spinner(self, stdscr: curses.window) -> None:
        apps, err = self._run_with_spinner(
            stdscr,
            "加载已安装软件",
            "正在读取 Pacman / AUR / 孤立依赖 / Flatpak / AppImage 列表...",
            lambda: list_installed_apps(home=self.home),
        )
        if err is not None:
            self.state.status_message = f"读取软件列表失败: {err}"
            return
        assert isinstance(apps, list)
        self.state.apps = apps
        self.state.apps_loaded = True
        valid_keys = {a.unique_key for a in apps if not a.protected}
        self.state.selected_apps &= valid_keys
        self.state.cursor = 0
        self.state.scroll_offset = 0
        tot_bytes = sum(a.size_bytes for a in apps)
        self.state.status_message = f"已加载 {len(apps)} 个软件/包，总占用 {format_bytes(tot_bytes)}（按 f 筛选来源）"

    def _run_clean_modal(self, stdscr: curses.window) -> None:
        chosen = self.state.selected_candidates()
        if not chosen:
            self.state.status_message = "尚未勾选任何项目（按 Space 勾选单项，或按 a 全选当前页）"
            return

        total_bytes = sum(c.size_bytes for c in chosen)
        mode_desc = (
            "移入系统回收站 (trash，可恢复)"
            if self.state.mode == "trash"
            else "永久删除 (delete，不可恢复！)"
        )
        border = curses.color_pair(4 if self.state.mode == "delete" else 3)
        body = [
            f"即将清理已勾选的 {len(chosen)} 项，预计释放 {format_bytes(total_bytes)}",
            f"当前模式: {mode_desc}",
        ]
        if self.state.mode == "delete":
            body.append("警告：永久删除模式不可撤销，请仔细核对已勾选项！")

        while True:
            self._render(stdscr)
            _draw_modal(
                stdscr,
                "确认执行清理",
                body,
                "[y] 确认执行    [n / Esc] 取消",
                border,
                border | curses.A_BOLD,
            )
            stdscr.refresh()
            ch = stdscr.getch()
            if ch in (ord("n"), ord("N"), 27, ord("q")):
                self.state.status_message = "已取消清理"
                return
            if ch in (ord("y"), ord("Y")):
                break

        summary = RunSummary(
            started_at=datetime.now(),
            dry_run=False,
            mode=self.state.mode,
        )
        cleaned_keys: set[str] = set()
        total = len(chosen)

        for idx, cand in enumerate(chosen, start=1):
            if idx == 1 or idx % 5 == 0 or idx == total:
                pct = int(idx * 100 / total)
                bar_len = 28
                filled = int(bar_len * idx / total)
                bar = "█" * filled + "░" * (bar_len - filled)
                _draw_modal(
                    stdscr,
                    "正在执行清理...",
                    [
                        f"[{bar}] {pct:3d}% ({idx}/{total})",
                        f"已释放: {format_bytes(summary.total_freed_bytes)}",
                        f"当前: {shorten_home(cand.path, self.home)}",
                    ],
                    "请勿强行中断",
                    curses.color_pair(1),
                    curses.color_pair(1) | curses.A_BOLD,
                )
                stdscr.refresh()

            res: ActionResult = execute_candidate(
                candidate=cand,
                mode=self.state.mode,
                dry_run=False,
                whitelist=self.state.config.general.whitelist,
                trash_dir=self.state.config.system_cache.trash_dir,
                home=self.home,
            )
            summary.results.append(res)
            if res.status == "cleaned":
                cleaned_keys.add(candidate_key(cand))

        summary.finished_at = datetime.now()

        log_note = ""
        if not self.no_log:
            try:
                log_path = write_run_log(
                    summary,
                    self.state.config.general.log_dir,
                    self.state.config.general.max_log_files,
                )
                log_note = f"日志已保存: {shorten_home(log_path, self.home)}"
            except OSError as exc:
                log_note = f"日志写入失败: {exc}"

        if self.state.config.general.notify:
            send_notification(summary)

        self.state.candidates = [c for c in self.state.candidates if candidate_key(c) not in cleaned_keys]
        self.state.selected -= cleaned_keys

        result_lines = [
            f"成功清理: {summary.cleaned_count} / {summary.total_candidates} 项",
            f"实际释放: {format_bytes(summary.total_freed_bytes)}",
            f"跳过: {summary.skipped_count} 项    失败: {summary.error_count} 项",
        ]
        if log_note:
            result_lines.append(log_note)
        if summary.error_count > 0:
            first_err = next((r for r in summary.results if r.status == "error"), None)
            if first_err:
                result_lines.append(f"首个错误: {first_err.detail}")

        res_border = curses.color_pair(2 if summary.error_count == 0 else 3)
        self._render(stdscr)
        _draw_modal(
            stdscr,
            "清理完成",
            result_lines,
            "按任意键继续...",
            res_border,
            res_border | curses.A_BOLD,
        )
        stdscr.refresh()
        stdscr.getch()
        self.state.status_message = (
            f"上次清理释放 {format_bytes(summary.total_freed_bytes)} "
            f"({summary.cleaned_count} 项成功，{summary.error_count} 项失败)"
        )

    def _run_uninstall_modal(self, stdscr: curses.window) -> None:
        chosen = self.state.selected_app_objects()
        if not chosen:
            self.state.status_message = "尚未勾选要卸载的软件（按 Space 勾选）"
            return

        total_bytes = sum(a.size_bytes for a in chosen)
        preview_names = ", ".join(a.name for a in chosen[:5])
        if len(chosen) > 5:
            preview_names += f" 等共 {len(chosen)} 个"

        body = [
            f"即将卸载 {len(chosen)} 个软件，预计释放约 {format_bytes(total_bytes)}",
            f"清单: {preview_names}",
            "Pacman/AUR 软件将调用 `sudo pacman -Rns`（会暂时切回终端输入密码）",
        ]
        dep_warns = [a.name for a in chosen if a.required_by]
        if dep_warns:
            body.append(f"注意: {', '.join(dep_warns[:3])} 存在其他依赖包，pacman 会给出详细提示")

        purge_data = False
        while True:
            self._render(stdscr)
            _draw_modal(
                stdscr,
                "确认卸载软件",
                body,
                "[y] 卸载    [p] 卸载并清理残留配置/缓存    [n / Esc] 取消",
                curses.color_pair(4),
                curses.color_pair(4) | curses.A_BOLD,
            )
            stdscr.refresh()
            ch = stdscr.getch()
            if ch in (ord("n"), ord("N"), 27, ord("q")):
                self.state.status_message = "已取消卸载"
                return
            if ch in (ord("y"), ord("Y")):
                purge_data = False
                break
            if ch in (ord("p"), ord("P")):
                purge_data = True
                break

        # Suspend curses cleanly so sudo / pacman / flatpak can interact with the real TTY
        curses.def_prog_mode()
        curses.endwin()
        try:
            print("\n" + "=" * 60)
            print(f"RubbishCleaner 软件卸载 ({len(chosen)} 个软件，清理残留={'是' if purge_data else '否'})")
            print("=" * 60)
            outcome = uninstall_apps(
                chosen,
                purge_data=purge_data,
                dry_run=False,
                force=False,
                mode=self.state.mode,
                interactive=True,
                home=self.home,
            )
            print("\n" + "-" * 60)
            print(
                f"卸载完成：成功 {len(outcome.succeeded)}，跳过 {len(outcome.skipped)}，"
                f"失败 {len(outcome.failed)}，预计释放 {format_bytes(outcome.estimated_freed_bytes)}"
            )
            if outcome.purged_paths:
                print(f"已同时清理残留目录/文件 {len(outcome.purged_paths)} 处：")
                for p in outcome.purged_paths[:10]:
                    print(f"  - {p}")
            for name, reason in outcome.failed[:5]:
                print(f"  [失败] {name}: {reason}")
            try:
                input("\n按 Enter 返回 RubbishCleaner TUI...")
            except EOFError:
                pass
        finally:
            curses.reset_prog_mode()
            curses.curs_set(0)
            stdscr.keypad(True)
            stdscr.refresh()

        # Reload app list to reflect actual system state
        self._load_apps_with_spinner(stdscr)
        self.state.status_message = (
            f"软件卸载完成：成功 {len(outcome.succeeded)} 个，失败 {len(outcome.failed)} 个"
        )

    def _add_current_to_whitelist(self) -> None:
        if self.state.is_apps_tab:
            self.status_hint("软件卸载页无需加入路径白名单")
            return
        vis = self.state.visible_candidates()
        if not vis or self.state.cursor >= len(vis):
            return
        cand = vis[self.state.cursor]
        if cand.action == "command":
            self.state.status_message = "命令类型条目不支持加入路径白名单"
            return

        entry = shorten_home(cand.path, self.home)
        try:
            saved_path = append_to_whitelist(entry, self.state.config.source_path)
            self.state.config.source_path = saved_path
            if entry not in self.state.config.general.whitelist:
                self.state.config.general.whitelist.append(entry)
            key = candidate_key(cand)
            self.state.candidates = [c for c in self.state.candidates if candidate_key(c) != key]
            self.state.selected.discard(key)
            self.state.status_message = f"已加入白名单并保存至 {shorten_home(saved_path, self.home)}: {entry}"
        except Exception as exc:
            self.state.status_message = f"写入白名单失败: {exc}"

    def status_hint(self, msg: str) -> None:
        self.state.status_message = msg

    def _prompt_search(self, stdscr: curses.window) -> None:
        query = list(self.state.search_query)
        curses.curs_set(1)
        try:
            while True:
                self.state.search_query = "".join(query)
                self.state.cursor = 0
                self.state.scroll_offset = 0
                self._render(stdscr, searching=True)
                max_y, max_x = stdscr.getmaxyx()
                prompt = f"搜索过滤 (Enter 确认 / Esc 清空): {self.state.search_query}"
                _safe_addstr(stdscr, max_y - 2, 0, pad_display(prompt, max_x), curses.color_pair(5))
                stdscr.refresh()
                ch = stdscr.getch()
                if ch in (10, 13, curses.KEY_ENTER):
                    break
                if ch == 27:
                    self.state.search_query = ""
                    break
                if ch in (curses.KEY_BACKSPACE, 127, 8):
                    if query:
                        query.pop()
                elif 32 <= ch <= 126:
                    query.append(chr(ch))
        finally:
            curses.curs_set(0)

    def _render(self, stdscr: curses.window, *, searching: bool = False) -> None:
        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()
        if max_y < 10 or max_x < 40:
            _safe_addstr(stdscr, 0, 0, "终端窗口过小，请放大窗口 (至少 40x10)。")
            return

        # Row 0: Header bar
        title = " RubbishCleaner TUI "
        _safe_addstr(stdscr, 0, 0, title, curses.color_pair(5) | curses.A_BOLD)
        x_pos = display_width(title) + 1

        if self.state.is_apps_tab:
            sel_cnt, sel_bytes = self.state.selected_apps_stats()
            src_label = APP_SOURCE_FILTERS[self.state.app_source_filter_idx][1]
            mode_tag = "[软件管理]"
            _safe_addstr(stdscr, 0, x_pos, mode_tag, curses.color_pair(7) | curses.A_BOLD)
            x_pos += display_width(mode_tag) + 2
            stats_str = (
                f"已勾选卸载: {sel_cnt} 个 ({format_bytes(sel_bytes)})  |  "
                f"来源: {src_label} (f切换)  |  排序: {APP_SORT_LABELS[self.state.app_sort_by]}"
            )
            _safe_addstr(stdscr, 0, x_pos, stats_str, curses.color_pair(1))
        else:
            sel_cnt, sel_bytes = self.state.selected_stats()
            tot_cnt = len(self.state.candidates)
            tot_bytes = sum(c.size_bytes for c in self.state.candidates)
            mode_tag = "[TRASH 回收站]" if self.state.mode == "trash" else "[DELETE 永久删除]"
            mode_attr = curses.color_pair(2 if self.state.mode == "trash" else 4) | curses.A_BOLD
            _safe_addstr(stdscr, 0, x_pos, mode_tag, mode_attr)
            x_pos += display_width(mode_tag) + 2
            stats_str = (
                f"已勾选: {sel_cnt} 项 ({format_bytes(sel_bytes)})  |  "
                f"总发现: {tot_cnt} 项 ({format_bytes(tot_bytes)})  |  排序: {SORT_LABELS[self.state.sort_by]}"
            )
            _safe_addstr(stdscr, 0, x_pos, stats_str, curses.color_pair(1))

        # Row 1: Category tabs
        tab_x = 0
        for idx, (tab_key, label) in enumerate(TAB_DEFS):
            cnt, sz = self.state.tab_stats(tab_key)
            if tab_key == "apps" and not self.state.apps_loaded:
                tab_text = f" {idx + 1}:{label} "
            elif max_x >= 115:
                tab_text = f" {idx + 1}:{label}({cnt}) "
            else:
                tab_text = f" {idx + 1}:{label} "
            attr = (curses.color_pair(5) | curses.A_BOLD) if idx == self.state.active_tab else curses.A_DIM
            _safe_addstr(stdscr, 1, tab_x, tab_text, attr)
            tab_x += display_width(tab_text) + 1
            if tab_x >= max_x:
                break

        # Row 2: Divider + optional search badge
        if self.state.search_query:
            filter_label = f"── 过滤: \"{self.state.search_query}\" (按 / 修改，Esc 清空) "
            _safe_addstr(stdscr, 2, 0, filter_label + "─" * max(0, max_x - display_width(filter_label)), curses.color_pair(3))
        else:
            _safe_addstr(stdscr, 2, 0, "─" * max_x, curses.A_DIM)

        list_top = 3
        detail_top = max_y - 5
        list_height = max(1, detail_top - list_top)

        if self.state.is_apps_tab:
            self._render_apps_list(stdscr, list_top, detail_top, list_height, max_x)
        else:
            self._render_candidates_list(stdscr, list_top, detail_top, list_height, max_x)

        # Status bar (row max_y - 2)
        if not searching:
            _safe_addstr(stdscr, max_y - 2, 0, pad_display(" " + self.state.status_message, max_x), curses.color_pair(1))

        # Keybinding help bar (row max_y - 1)
        if self.state.is_apps_tab:
            help_bar = " ↑↓/jk:移动  Space:勾选  f:筛选来源  /:搜索  s:排序  1-7/Tab:切页  r:刷新  Enter:卸载软件  q:退出"
        else:
            help_bar = " ↑↓/jk:移动  Space:勾选  a:全选  i:反选  1-7/Tab:分类  /:搜索  s:排序  m:模式  w:加白名单  r:重扫  Enter:清理  q:退出"
        _safe_addstr(stdscr, max_y - 1, 0, pad_display(help_bar, max_x - 1), curses.A_REVERSE)

    def _render_candidates_list(
        self,
        stdscr: curses.window,
        list_top: int,
        detail_top: int,
        list_height: int,
        max_x: int,
    ) -> None:
        vis = self.state.visible_candidates()
        self.state.clamp_cursor(len(vis), list_height)

        if not vis:
            msg = "当前分类/过滤条件下没有可清理项目。" if self.state.candidates else "没有发现符合清理条件的项目，系统很干净！"
            _safe_addstr(stdscr, list_top + 1, 2, msg, curses.color_pair(2))
        else:
            slice_items = vis[self.state.scroll_offset : self.state.scroll_offset + list_height]
            for row_idx, cand in enumerate(slice_items):
                abs_idx = self.state.scroll_offset + row_idx
                is_cur = abs_idx == self.state.cursor
                is_sel = candidate_key(cand) in self.state.selected
                y = list_top + row_idx

                chk = "[x]" if is_sel else "[ ]"
                size_str = f"{format_bytes(cand.size_bytes):>10}" if cand.action != "command" else "       CMD"
                age_str = f"{cand.age_days:>4.0f}d" if cand.action != "command" else "    -"
                badge = f"[{CATEGORY_BADGES.get(cand.category, cand.category)}]"
                target = " ".join(cand.command or []) if cand.action == "command" else shorten_home(cand.path, self.home)

                prefix = f" {chk} {size_str} {age_str} {badge} "
                rem_w = max(8, max_x - display_width(prefix) - 1)
                row_text = prefix + truncate_display(target, rem_w)

                if is_cur:
                    _safe_addstr(stdscr, y, 0, pad_display(row_text, max_x), curses.color_pair(6) | curses.A_BOLD)
                else:
                    _safe_addstr(stdscr, y, 1, chk, curses.color_pair(2) | curses.A_BOLD if is_sel else curses.A_DIM)
                    if cand.size_bytes >= 200 * 1024 * 1024:
                        sz_attr = curses.color_pair(4) | curses.A_BOLD
                    elif cand.size_bytes >= 20 * 1024 * 1024:
                        sz_attr = curses.color_pair(3)
                    else:
                        sz_attr = curses.A_NORMAL
                    _safe_addstr(stdscr, y, 5, size_str, sz_attr)
                    _safe_addstr(stdscr, y, 16, age_str, curses.A_DIM)
                    _safe_addstr(stdscr, y, 22, badge, curses.color_pair(7))
                    path_x = 22 + display_width(badge) + 1
                    _safe_addstr(stdscr, y, path_x, truncate_display(target, max(8, max_x - path_x - 1)), curses.A_NORMAL)

        # Details panel
        _safe_addstr(stdscr, detail_top, 0, "─" * max_x, curses.A_DIM)
        if vis and self.state.cursor < len(vis):
            cur_cand = vis[self.state.cursor]
            target_full = " ".join(cur_cand.command or []) if cur_cand.action == "command" else str(cur_cand.path)
            act_label = (
                "执行命令"
                if cur_cand.action == "command"
                else ("永久删除" if (cur_cand.action == "delete" or self.state.mode == "delete") else "移入回收站")
            )
            pos_info = f"({self.state.cursor + 1}/{len(vis)})"
            _safe_addstr(stdscr, detail_top + 1, 1, f"路径 {pos_info}: {target_full}", curses.A_BOLD)
            _safe_addstr(
                stdscr,
                detail_top + 2,
                1,
                f"规则: {cur_cand.rule}  |  动作: {act_label}  |  原因: {cur_cand.reason}",
                curses.A_DIM,
            )
        else:
            _safe_addstr(stdscr, detail_top + 1, 1, "提示: 按 6 查看大文件，按 7 进入软件卸载，按 r 重新扫描。", curses.A_DIM)

    def _render_apps_list(
        self,
        stdscr: curses.window,
        list_top: int,
        detail_top: int,
        list_height: int,
        max_x: int,
    ) -> None:
        vis = self.state.visible_apps()
        self.state.clamp_cursor(len(vis), list_height)

        if not vis:
            msg = "当前筛选条件下没有匹配的软件。"
            _safe_addstr(stdscr, list_top + 1, 2, msg, curses.color_pair(2))
        else:
            slice_items = vis[self.state.scroll_offset : self.state.scroll_offset + list_height]
            for row_idx, app in enumerate(slice_items):
                abs_idx = self.state.scroll_offset + row_idx
                is_cur = abs_idx == self.state.cursor
                is_sel = app.unique_key in self.state.selected_apps
                y = list_top + row_idx

                chk = "[!]" if app.protected else ("[x]" if is_sel else "[ ]")
                size_str = f"{format_bytes(app.size_bytes):>10}"
                badge = f"[{APP_SOURCE_BADGES.get(app.source, app.source)}]"
                name_col = pad_display(app.name, 26)
                desc_part = app.description or app.app_id
                prefix = f" {chk} {size_str} {badge} {name_col} "
                rem_w = max(8, max_x - display_width(prefix) - 1)
                row_text = prefix + truncate_display(desc_part, rem_w)

                if is_cur:
                    _safe_addstr(stdscr, y, 0, pad_display(row_text, max_x), curses.color_pair(6) | curses.A_BOLD)
                else:
                    if app.protected:
                        chk_attr = curses.color_pair(4)
                    elif is_sel:
                        chk_attr = curses.color_pair(2) | curses.A_BOLD
                    else:
                        chk_attr = curses.A_DIM
                    _safe_addstr(stdscr, y, 1, chk, chk_attr)
                    if app.size_bytes >= 200 * 1024 * 1024:
                        sz_attr = curses.color_pair(4) | curses.A_BOLD
                    elif app.size_bytes >= 30 * 1024 * 1024:
                        sz_attr = curses.color_pair(3)
                    else:
                        sz_attr = curses.A_NORMAL
                    _safe_addstr(stdscr, y, 5, size_str, sz_attr)
                    badge_attr = curses.color_pair(3 if app.source == "orphan" else 7)
                    _safe_addstr(stdscr, y, 16, badge, badge_attr)
                    name_x = 16 + display_width(badge) + 1
                    _safe_addstr(stdscr, y, name_x, name_col, curses.A_BOLD if not app.protected else curses.A_DIM)
                    desc_x = name_x + display_width(name_col) + 1
                    _safe_addstr(stdscr, y, desc_x, truncate_display(desc_part, max(8, max_x - desc_x - 1)), curses.A_DIM)

        # Details panel
        _safe_addstr(stdscr, detail_top, 0, "─" * max_x, curses.A_DIM)
        if vis and self.state.cursor < len(vis):
            app = vis[self.state.cursor]
            pos_info = f"({self.state.cursor + 1}/{len(vis)})"
            ver = f" v{app.version}" if app.version else ""
            lock_str = f"  [核心保护: {app.protected_reason}]" if app.protected else ""
            _safe_addstr(
                stdscr,
                detail_top + 1,
                1,
                f"软件 {pos_info}: {app.name}{ver}  (ID: {app.app_id}){lock_str}",
                curses.color_pair(4) | curses.A_BOLD if app.protected else curses.A_BOLD,
            )
            req_str = f"被依赖: {', '.join(app.required_by[:4])}" if app.required_by else "无其他包依赖"
            _safe_addstr(
                stdscr,
                detail_top + 2,
                1,
                f"说明: {app.description or '-'}  |  {req_str}",
                curses.A_DIM,
            )
        else:
            _safe_addstr(stdscr, detail_top + 1, 1, "提示: 按 f 切换来源（含孤立依赖），按 / 搜索软件，按 r 刷新。", curses.A_DIM)

    def _on_tab_changed(self, stdscr: curses.window) -> None:
        self.state.cursor = 0
        self.state.scroll_offset = 0
        if self.state.is_apps_tab and not self.state.apps_loaded:
            self._load_apps_with_spinner(stdscr)

    def _main_loop(self, stdscr: curses.window) -> None:
        curses.curs_set(0)
        stdscr.keypad(True)
        self._init_colors()

        if self.state.is_apps_tab:
            self._load_apps_with_spinner(stdscr)
        else:
            self._run_scan_with_spinner(stdscr)

        while True:
            self._render(stdscr)
            stdscr.refresh()
            ch = stdscr.getch()

            max_y, _ = stdscr.getmaxyx()
            list_height = max(1, (max_y - 5) - 3)
            vis_len = len(self.state.visible_apps()) if self.state.is_apps_tab else len(self.state.visible_candidates())

            if ch in (ord("q"), ord("Q")):
                break
            elif ch == curses.KEY_RESIZE:
                continue
            elif ch in (curses.KEY_DOWN, ord("j")):
                if vis_len:
                    self.state.cursor = min(vis_len - 1, self.state.cursor + 1)
            elif ch in (curses.KEY_UP, ord("k")):
                if vis_len:
                    self.state.cursor = max(0, self.state.cursor - 1)
            elif ch in (curses.KEY_NPAGE, ord("d")):
                if vis_len:
                    self.state.cursor = min(vis_len - 1, self.state.cursor + list_height)
            elif ch in (curses.KEY_PPAGE, ord("u")):
                if vis_len:
                    self.state.cursor = max(0, self.state.cursor - list_height)
            elif ch == ord("g"):
                self.state.cursor = 0
            elif ch == ord("G"):
                if vis_len:
                    self.state.cursor = vis_len - 1
            elif ch == ord(" "):
                self.state.toggle_current()
                if vis_len and self.state.cursor < vis_len - 1:
                    self.state.cursor += 1
            elif ch == ord("a"):
                self.state.toggle_all_visible()
            elif ch == ord("i"):
                self.state.invert_visible()
            elif ch in (9, curses.KEY_RIGHT, ord("l")):
                self.state.active_tab = (self.state.active_tab + 1) % len(TAB_DEFS)
                self._on_tab_changed(stdscr)
            elif ch in (curses.KEY_BTAB, curses.KEY_LEFT, ord("h")):
                self.state.active_tab = (self.state.active_tab - 1) % len(TAB_DEFS)
                self._on_tab_changed(stdscr)
            elif ord("1") <= ch <= ord(str(len(TAB_DEFS))):
                self.state.active_tab = ch - ord("1")
                self._on_tab_changed(stdscr)
            elif ch == ord("/"):
                self._prompt_search(stdscr)
            elif ch == 27 and self.state.search_query:
                self.state.search_query = ""
                self.state.cursor = 0
                self.state.scroll_offset = 0
                self.state.status_message = "已清除搜索过滤"
            elif ch == ord("s"):
                self.state.cycle_sort()
            elif ch == ord("f") and self.state.is_apps_tab:
                self.state.cycle_app_source_filter()
            elif ch == ord("m") and not self.state.is_apps_tab:
                self.state.toggle_mode()
            elif ch == ord("w") and not self.state.is_apps_tab:
                self._add_current_to_whitelist()
            elif ch == ord("r"):
                if self.state.is_apps_tab:
                    self._load_apps_with_spinner(stdscr)
                else:
                    self._run_scan_with_spinner(stdscr)
            elif ch in (10, 13, curses.KEY_ENTER, ord("c")):
                if self.state.is_apps_tab:
                    self._run_uninstall_modal(stdscr)
                else:
                    self._run_clean_modal(stdscr)


def launch_tui(
    config: AppConfig,
    *,
    mode: DeletionMode | None = None,
    categories: list[str] | None = None,
    initial_tab: str | None = None,
    no_log: bool = False,
) -> int:
    """Launch the interactive RubbishCleaner TUI."""
    app = RubbishCleanerTui(
        config,
        mode=mode,
        categories=categories,
        initial_tab=initial_tab,
        no_log=no_log,
    )
    return app.run()
