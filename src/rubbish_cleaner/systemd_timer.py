"""Generate, install, and manage systemd --user service and timer units."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from .config import xdg_config_home

SERVICE_NAME = "rubbish-cleaner.service"
TIMER_NAME = "rubbish-cleaner.timer"


def default_systemd_user_dir() -> Path:
    return xdg_config_home() / "systemd" / "user"


def _resolve_exec_start(config_path: Path | None = None, dry_run: bool = False) -> tuple[str, str | None]:
    """Build an ExecStart command that works reliably inside systemd --user."""
    extra_args = ["clean", "--yes"]
    if dry_run:
        extra_args.append("--dry-run")
    if config_path is not None:
        extra_args.extend(["--config", str(config_path.expanduser().resolve())])

    # Use current Python + package src directory so it works with or without pip install.
    src_dir = Path(__file__).resolve().parent.parent
    py_exe = sys.executable or "/usr/bin/python3"
    exec_cmd = " ".join([py_exe, "-m", "rubbish_cleaner", *extra_args])
    return exec_cmd, str(src_dir)


def render_service_unit(config_path: Path | None = None, dry_run: bool = False) -> str:
    exec_start, pythonpath = _resolve_exec_start(config_path=config_path, dry_run=dry_run)
    env_line = f'Environment="PYTHONPATH={pythonpath}"\n' if pythonpath else ""
    return (
        "[Unit]\n"
        "Description=RubbishCleaner daily junk, cache, and build artifact cleanup\n"
        "After=default.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"{env_line}"
        "Nice=19\n"
        "IOSchedulingClass=idle\n"
        f"ExecStart={exec_start}\n"
    )


def render_timer_unit(on_calendar: str = "*-*-* 03:30:00", randomized_delay: str = "15m") -> str:
    return (
        "[Unit]\n"
        "Description=Run RubbishCleaner daily\n\n"
        "[Timer]\n"
        f"OnCalendar={on_calendar}\n"
        "Persistent=true\n"
        f"RandomizedDelaySec={randomized_delay}\n"
        f"Unit={SERVICE_NAME}\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def install_systemd_timer(
    *,
    unit_dir: Path | None = None,
    on_calendar: str = "*-*-* 03:30:00",
    randomized_delay: str = "15m",
    config_path: Path | None = None,
    dry_run_service: bool = False,
    enable: bool = False,
) -> tuple[Path, Path, str]:
    """Write systemd --user service and timer files, optionally enabling the timer."""
    target_dir = (unit_dir or default_systemd_user_dir()).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)

    service_path = target_dir / SERVICE_NAME
    timer_path = target_dir / TIMER_NAME

    service_path.write_text(
        render_service_unit(config_path=config_path, dry_run=dry_run_service),
        encoding="utf-8",
    )
    timer_path.write_text(
        render_timer_unit(on_calendar=on_calendar, randomized_delay=randomized_delay),
        encoding="utf-8",
    )

    if not enable:
        return (
            service_path,
            timer_path,
            "已生成单元文件。运行以下命令启用每日定时器：\n"
            f"  systemctl --user daemon-reload\n"
            f"  systemctl --user enable --now {TIMER_NAME}",
        )

    if not shutil.which("systemctl"):
        return service_path, timer_path, "未找到 systemctl，仅生成了单元文件。"

    reload_proc = subprocess.run(
        ["systemctl", "--user", "daemon-reload"],
        capture_output=True,
        text=True,
        check=False,
    )
    if reload_proc.returncode != 0:
        err = (reload_proc.stderr or reload_proc.stdout).strip()
        return service_path, timer_path, f"单元文件已写入，但 daemon-reload 失败: {err}"

    enable_proc = subprocess.run(
        ["systemctl", "--user", "enable", "--now", TIMER_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    if enable_proc.returncode != 0:
        err = (enable_proc.stderr or enable_proc.stdout).strip()
        return service_path, timer_path, f"单元文件已写入，但启用定时器失败: {err}"

    return service_path, timer_path, f"已安装并启用 {TIMER_NAME}（触发规则: {on_calendar}，开机补跑: Persistent=true）。"


def uninstall_systemd_timer(unit_dir: Path | None = None) -> str:
    """Disable and remove systemd --user unit files."""
    target_dir = (unit_dir or default_systemd_user_dir()).expanduser()
    if shutil.which("systemctl"):
        subprocess.run(
            ["systemctl", "--user", "disable", "--now", TIMER_NAME],
            capture_output=True,
            text=True,
            check=False,
        )
    removed: list[str] = []
    for name in (TIMER_NAME, SERVICE_NAME):
        p = target_dir / name
        if p.exists():
            p.unlink()
            removed.append(str(p))
    if shutil.which("systemctl"):
        subprocess.run(
            ["systemctl", "--user", "daemon-reload"],
            capture_output=True,
            text=True,
            check=False,
        )
    if removed:
        return "已停用并删除:\n  " + "\n  ".join(removed)
    return "未发现已安装的 systemd 定时器文件。"


def get_timer_status() -> str:
    """Return status output from `systemctl --user` for the timer."""
    if not shutil.which("systemctl"):
        return "未找到 systemctl。"
    proc = subprocess.run(
        ["systemctl", "--user", "list-timers", "--all", TIMER_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    output = (proc.stdout or proc.stderr).strip()
    return output or "无法获取定时器状态。"
