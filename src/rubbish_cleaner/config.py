"""Configuration schema, defaults, and TOML loader for RubbishCleaner."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

DeletionMode = Literal["trash", "delete"]


def xdg_config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")).expanduser()


def xdg_state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")).expanduser()


def xdg_cache_home() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")).expanduser()


def xdg_data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")).expanduser()


def default_config_path() -> Path:
    return xdg_config_home() / "rubbish-cleaner" / "config.toml"


def default_log_dir() -> Path:
    return xdg_state_home() / "rubbish-cleaner" / "logs"


@dataclass
class GeneralConfig:
    mode: DeletionMode = "trash"
    log_dir: Path = field(default_factory=default_log_dir)
    max_log_files: int = 30
    notify: bool = False
    whitelist: list[str] = field(
        default_factory=lambda: [
            "~/.ssh",
            "~/.gnupg",
            "~/.config",
            "~/Projects/RubbishCleaner",
        ]
    )


@dataclass
class SystemCacheConfig:
    enabled: bool = True
    clean_user_cache: bool = True
    user_cache_dir: Path = field(default_factory=xdg_cache_home)
    user_cache_min_age_days: int = 14
    user_cache_excludes: list[str] = field(
        default_factory=lambda: [
            "fontconfig",
            "mesa_shader_cache",
            "mesa_shader_cache_db",
            "nvidia",
            "pip",
            "uv",
            "yarn",
            "pnpm",
            "go-build",
            "yay",
            "paru",
            "thumbnails",
        ]
    )
    clean_thumbnails: bool = True
    thumbnails_min_age_days: int = 30
    clean_trash: bool = True
    trash_dir: Path = field(default_factory=lambda: xdg_data_home() / "Trash")
    trash_min_age_days: int = 14
    clean_tmp: bool = True
    tmp_dir: Path = field(default_factory=lambda: Path("/tmp"))
    tmp_min_age_days: int = 7
    clean_aur_cache: bool = True
    aur_cache_dirs: list[Path] = field(
        default_factory=lambda: [
            xdg_cache_home() / "yay",
            xdg_cache_home() / "paru" / "clone",
        ]
    )
    aur_cache_min_age_days: int = 14
    vacuum_user_journal: bool = False
    journal_vacuum_time: str = "14d"
    run_paccache: bool = False
    paccache_keep: int = 2


@dataclass
class InstallersConfig:
    enabled: bool = True
    directories: list[Path] = field(default_factory=lambda: [Path.home() / "Downloads"])
    min_age_days: int = 14
    max_depth: int = 1
    min_size_bytes: int = 0
    extensions: list[str] = field(
        default_factory=lambda: [
            ".pkg.tar.zst",
            ".pkg.tar.xz",
            ".pkg.tar.gz",
            ".deb",
            ".rpm",
            ".AppImage",
            ".iso",
            ".img",
            ".dmg",
            ".exe",
            ".msi",
            ".whl",
            ".zip",
            ".tar.gz",
            ".tgz",
            ".tar.xz",
            ".tar.zst",
            ".tar.bz2",
            ".7z",
            ".rar",
        ]
    )


@dataclass
class DevCacheConfig:
    enabled: bool = True
    min_age_days: int = 14
    clean_pip: bool = True
    clean_uv: bool = True
    clean_npm: bool = True
    clean_yarn: bool = True
    clean_pnpm: bool = True
    clean_cargo: bool = True
    clean_go_build: bool = True
    clean_gradle: bool = False
    clean_docker_builder: bool = False
    docker_until: str = "168h"
    custom_cache_dirs: list[Path] = field(default_factory=list)


@dataclass
class BuildArtifactsConfig:
    enabled: bool = True
    roots: list[Path] = field(default_factory=lambda: [Path.home() / "Projects"])
    max_depth: int = 4
    project_idle_days: int = 14
    node_modules_idle_days: int = 30
    python_cache_idle_days: int = 7
    clean_rust_target: bool = True
    clean_node_modules: bool = True
    clean_node_build: bool = True
    clean_python_caches: bool = True
    clean_cmake_build: bool = True
    clean_jvm_build: bool = True
    clean_dotnet_build: bool = True
    skip_dir_names: list[str] = field(
        default_factory=lambda: [
            ".git",
            ".hg",
            ".svn",
            ".venv",
            "venv",
            ".idea",
            ".vscode",
        ]
    )


@dataclass
class LargeFilesConfig:
    enabled: bool = True
    # Safety: by default, large files are shown in `scan` and TUI for manual review,
    # and skipped during unattended daily `clean --yes` unless explicitly selected.
    auto_clean: bool = False
    directories: list[Path] = field(default_factory=lambda: [Path.home()])
    min_size_mb: int = 200
    min_age_days: int = 0
    max_depth: int = 6
    max_results: int = 200
    exclude_dir_names: list[str] = field(
        default_factory=lambda: [
            ".git",
            ".hg",
            ".svn",
            ".cache",
            ".local",
            ".config",
            ".cargo",
            ".rustup",
            ".npm",
            ".pnpm-store",
            ".gradle",
            ".m2",
            ".venv",
            "venv",
            "node_modules",
            "target",
            ".steam",
            ".wine",
            ".mozilla",
            ".thunderbird",
            ".gnupg",
            ".ssh",
        ]
    )


@dataclass
class AppConfig:
    general: GeneralConfig = field(default_factory=GeneralConfig)
    system_cache: SystemCacheConfig = field(default_factory=SystemCacheConfig)
    installers: InstallersConfig = field(default_factory=InstallersConfig)
    dev_cache: DevCacheConfig = field(default_factory=DevCacheConfig)
    build_artifacts: BuildArtifactsConfig = field(default_factory=BuildArtifactsConfig)
    large_files: LargeFilesConfig = field(default_factory=LargeFilesConfig)
    source_path: Path | None = None


def _expand_path(value: str | Path) -> Path:
    return Path(os.path.expandvars(str(value))).expanduser()


def _expand_paths(values: list[str]) -> list[Path]:
    return [_expand_path(v) for v in values]


def _apply_section(obj: Any, data: dict[str, Any], path_fields: set[str], path_list_fields: set[str]) -> None:
    for key, value in data.items():
        if not hasattr(obj, key):
            raise ValueError(f"Unknown configuration key: {key!r}")
        if key in path_fields:
            setattr(obj, key, _expand_path(value))
        elif key in path_list_fields:
            if not isinstance(value, list):
                raise ValueError(f"Configuration key {key!r} must be a list")
            setattr(obj, key, _expand_paths(value))
        else:
            setattr(obj, key, value)


def load_config(config_path: Path | None = None) -> AppConfig:
    """Load configuration from a TOML file, falling back to defaults."""
    cfg = AppConfig()
    resolved_path: Path | None = None

    if config_path is not None:
        resolved_path = _expand_path(config_path)
        if not resolved_path.is_file():
            raise FileNotFoundError(f"Config file not found: {resolved_path}")
    else:
        candidates = [
            default_config_path(),
            Path.cwd() / "config.toml",
        ]
        for cand in candidates:
            if cand.is_file():
                resolved_path = cand
                break

    if resolved_path is None:
        return cfg

    with resolved_path.open("rb") as fh:
        raw = tomllib.load(fh)

    if "general" in raw:
        _apply_section(cfg.general, raw["general"], {"log_dir"}, set())
        if cfg.general.mode not in ("trash", "delete"):
            raise ValueError(f"general.mode must be 'trash' or 'delete', got {cfg.general.mode!r}")

    if "system_cache" in raw:
        _apply_section(
            cfg.system_cache,
            raw["system_cache"],
            {"user_cache_dir", "trash_dir", "tmp_dir"},
            {"aur_cache_dirs"},
        )

    if "installers" in raw:
        _apply_section(cfg.installers, raw["installers"], set(), {"directories"})

    if "dev_cache" in raw:
        _apply_section(cfg.dev_cache, raw["dev_cache"], set(), {"custom_cache_dirs"})

    if "build_artifacts" in raw:
        _apply_section(cfg.build_artifacts, raw["build_artifacts"], set(), {"roots"})

    if "large_files" in raw:
        _apply_section(cfg.large_files, raw["large_files"], set(), {"directories"})

    cfg.source_path = resolved_path
    return cfg


def append_to_whitelist(entry: str, config_path: Path | None = None) -> Path:
    """Safely append a path or pattern to `general.whitelist` in the TOML config file."""
    target = _expand_path(config_path) if config_path is not None else default_config_path()
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")

    text = target.read_text(encoding="utf-8")
    escaped = entry.replace("\\", "\\\\").replace('"', '\\"')
    quoted = f'"{escaped}"'

    # Check if already present
    parsed = tomllib.loads(text)
    existing = parsed.get("general", {}).get("whitelist", [])
    if entry in existing:
        return target

    lines = text.splitlines(keepends=True)
    new_lines: list[str] | None = None
    in_general = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_general = stripped == "[general]"
            continue
        if in_general and stripped.startswith("whitelist") and "=" in stripped:
            # Single-line list: whitelist = [...]
            if "[" in stripped and "]" in stripped:
                bracket_idx = line.rfind("]")
                before = line[:bracket_idx].rstrip()
                sep = ", " if not before.endswith("[") else ""
                updated_line = f"{before}{sep}{quoted}]\n"
                new_lines = lines[:idx] + [updated_line] + lines[idx + 1 :]
                break
            # Multi-line list: find closing `]`
            for end_idx in range(idx + 1, len(lines)):
                if lines[end_idx].strip().startswith("]"):
                    indent = "  "
                    new_lines = lines[:end_idx] + [f"{indent}{quoted},\n"] + lines[end_idx:]
                    break
            break

    if new_lines is None:
        # Fallback: append under [general] or create [general]
        if "[general]" in text:
            for idx, line in enumerate(lines):
                if line.strip() == "[general]":
                    new_lines = lines[: idx + 1] + [f"whitelist = [{quoted}]\n"] + lines[idx + 1 :]
                    break
        else:
            new_lines = [f"[general]\nwhitelist = [{quoted}]\n\n", *lines]

    updated_text = "".join(new_lines or lines)
    # Validate before writing
    tomllib.loads(updated_text)
    target.write_text(updated_text, encoding="utf-8")
    return target


DEFAULT_CONFIG_TOML = """\
# RubbishCleaner 配置文件
# 默认加载路径: ~/.config/rubbish-cleaner/config.toml

[general]
# 删除模式:
#   "trash"  - 优先移入系统回收站 (~/.local/share/Trash)，可随时恢复（推荐）
#   "delete" - 直接永久删除（仍受白名单、受保护路径和天数阈值保护）
mode = "trash"

# 日志存放目录与最大保留份数
log_dir = "~/.local/state/rubbish-cleaner/logs"
max_log_files = 30

# 清理完成后是否发送桌面通知（需要 notify-send）
notify = false

# 白名单：支持精确路径、目录前缀和通配符（命中后绝不清理）
whitelist = [
  "~/.ssh",
  "~/.gnupg",
  "~/.config",
  "~/Projects/RubbishCleaner",
  # "~/Downloads/important.iso",
  # "*keep*",
]

[system_cache]
enabled = true

# 清理 ~/.cache 下超期未修改的条目（dev_cache / aur 等单独规则的目录默认排除）
clean_user_cache = true
user_cache_dir = "~/.cache"
user_cache_min_age_days = 14
user_cache_excludes = [
  "fontconfig",
  "mesa_shader_cache",
  "mesa_shader_cache_db",
  "nvidia",
  "pip",
  "uv",
  "yarn",
  "pnpm",
  "go-build",
  "yay",
  "paru",
  "thumbnails",
]

# 清理缩略图缓存 (~/.cache/thumbnails)
clean_thumbnails = true
thumbnails_min_age_days = 30

# 清理回收站中超过 N 天的旧文件（此项为永久清理）
clean_trash = true
trash_dir = "~/.local/share/Trash"
trash_min_age_days = 14

# 清理 /tmp 中属于当前用户且超期的文件/目录
clean_tmp = true
tmp_dir = "/tmp"
tmp_min_age_days = 7

# 清理 Arch AUR 助手 (yay / paru) 的旧构建缓存
clean_aur_cache = true
aur_cache_dirs = [
  "~/.cache/yay",
  "~/.cache/paru/clone",
]
aur_cache_min_age_days = 14

# 是否清理当前用户的 systemd journal 日志（可选）
vacuum_user_journal = false
journal_vacuum_time = "14d"

# 是否运行 paccache（通常需要 root/sudo，用户级定时器下建议保持 false）
run_paccache = false
paccache_keep = 2

[installers]
enabled = true
# 扫描安装包的目录
directories = ["~/Downloads"]
# 超过多少天未修改才视为旧安装包
min_age_days = 14
# 扫描递归深度（1 表示仅扫描目录顶层，避免误伤解压后的项目文件）
max_depth = 1
# 最小文件大小（字节），0 表示不限制
min_size_bytes = 0
# 匹配的安装包与归档后缀（不区分大小写）
extensions = [
  ".pkg.tar.zst",
  ".pkg.tar.xz",
  ".pkg.tar.gz",
  ".deb",
  ".rpm",
  ".AppImage",
  ".iso",
  ".img",
  ".dmg",
  ".exe",
  ".msi",
  ".whl",
  ".zip",
  ".tar.gz",
  ".tgz",
  ".tar.xz",
  ".tar.zst",
  ".tar.bz2",
  ".7z",
  ".rar",
]

[dev_cache]
enabled = true
# 缓存目录/条目超过多少天未修改才清理
min_age_days = 14
clean_pip = true
clean_uv = true
clean_npm = true
clean_yarn = true
clean_pnpm = true
clean_cargo = true
clean_go_build = true
clean_gradle = false

# Docker 构建缓存清理（需要 docker 服务运行且当前用户有权限）
clean_docker_builder = false
docker_until = "168h"

# 额外的自定义缓存目录
custom_cache_dirs = []

[build_artifacts]
enabled = true
# 扫描项目编译产物的根目录
roots = ["~/Projects"]
max_depth = 4

# 只有当整个项目（排除编译产物自身）超过 N 天没有代码改动时，才清理该项目的编译产物
project_idle_days = 14
# node_modules 单独使用更长的闲置天数，避免频繁重装依赖
node_modules_idle_days = 30
# Python 缓存 (__pycache__ / .pytest_cache / .ruff_cache / .mypy_cache) 闲置天数
python_cache_idle_days = 7

clean_rust_target = true
clean_node_modules = true
clean_node_build = true
clean_python_caches = true
clean_cmake_build = true
clean_jvm_build = true
clean_dotnet_build = true

# 遍历项目树时跳过的目录名
skip_dir_names = [
  ".git",
  ".hg",
  ".svn",
  ".venv",
  "venv",
  ".idea",
  ".vscode",
]

[large_files]
enabled = true
# 安全开关：默认 false（仅在 scan 与 TUI 的“大文件”标签页中展示供手动勾选，
# 每日定时 clean --yes 不会自动删个人大文件；除非显式传 --category large_files 或设为 true）
auto_clean = false
# 扫描大文件的目录
directories = ["~"]
# 大文件阈值（MiB）
min_size_mb = 200
# 最小闲置天数（0 表示不论新旧都列出供人工判断）
min_age_days = 0
max_depth = 6
max_results = 200
# 跳过隐藏内部目录与已被其他规则覆盖的目录
exclude_dir_names = [
  ".git",
  ".hg",
  ".svn",
  ".cache",
  ".local",
  ".config",
  ".cargo",
  ".rustup",
  ".npm",
  ".pnpm-store",
  ".gradle",
  ".m2",
  ".venv",
  "venv",
  "node_modules",
  "target",
  ".steam",
  ".wine",
  ".mozilla",
  ".thunderbird",
  ".gnupg",
  ".ssh",
]
"""
