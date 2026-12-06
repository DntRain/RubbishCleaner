# RubbishCleaner

一个面向 Linux（特别适配 Arch Linux + systemd）的**零第三方依赖** Python 每日垃圾清理工具，用于安全地清理：

1. **系统与应用缓存 (`system_cache`)**：`~/.cache` 长期闲置条目、缩略图缓存、`~/.local/share/Trash` 过期回收站文件、`/tmp` 中属于当前用户的旧临时文件、Arch AUR (`yay` / `paru`) 构建缓存，以及可选的 `journalctl --user` / `paccache`。
2. **旧安装包与归档 (`installers`)**：`~/Downloads` 等目录中超过 N 天的 `.pkg.tar.zst`、`.deb`、`.rpm`、`.AppImage`、`.iso`、`.zip`、`.tar.*`、`.whl` 等。
3. **开发工具与包管理器缓存 (`dev_cache`)**：`pip`、`uv`、`npm`、`yarn`、`pnpm`、`cargo`（按单个过期 crate 精准清理）、`go-build`、`gradle`、自定义缓存目录，以及可选的 Docker builder prune。
4. **项目编译产物 (`build_artifacts`)**：扫描 `~/Projects` 等目录，**先验证项目标志文件，再检查项目源码最近修改时间**，仅在项目闲置超过设定天数后才清理：
   - Rust：`Cargo.toml` → `target/`
   - Node.js：`package.json` → `node_modules/`（默认 30 天）、`dist/`、`build/`、`.next/`、`.nuxt/`、`.turbo/` 等（默认 14 天）
   - Python：`__pycache__/`、`.pytest_cache/`、`.mypy_cache/`、`.ruff_cache/`、`.tox/`（默认 7 天）
   - CMake：`CMakeLists.txt` → `build/`、`cmake-build-*`
   - JVM：`pom.xml` → `target/`；`build.gradle*` → `build/`、`.gradle/`
   - .NET：`*.csproj` / `*.fsproj` → `bin/`、`obj/`
5. **大文件清理 (`large_files`)**：扫描超过阈值（默认 200 MiB）的大文件并按体积降序排列，默认 `auto_clean = false`（仅在 `scan` 与 TUI 的“大文件”标签页中供人工勾选，不会在每日定时任务里自动误删个人文件）。
6. **软件卸载 (`apps`)**：支持列出并安全卸载 **Pacman / AUR / Arch 孤立依赖 (`pacman -Qtd`) / Flatpak / AppImage** 软件，内置核心系统包保护锁，并可选同时清理用户目录下的残留配置/缓存。

---

## 安全设计

- **默认安全预览**：`scan` 和 `clean --dry-run` 绝不修改任何文件；交互执行 `clean` 时也会先打印预览并要求确认。
- **优先移入回收站 (`mode = "trash"`)**：遵循 FreeDesktop.org Trash 规范（优先调用 `gio trash`，不可用时自动回退到纯 Python 写入 `~/.local/share/Trash/{files,info}`），随时可还原。
- **内置受保护路径红线**：硬编码禁止删除 `/`, `/home`, `~`, `~/.ssh`, `~/.gnupg`, `~/.config`, `~/Projects`, `~/Downloads` 等核心路径。
- **白名单保护**：支持精确路径、目录前缀和通配符（如 `*keep*`）。
- **活跃项目防误删**：清理编译产物前会计算项目源码与产物自身的最新修改时间，只要最近还在开发或刚编译过，自动跳过。
- **不穿透软链接**：计算大小与删除时均不跟随符号链接。

---

## 快速开始

需要 Python 3.11+，**无需安装任何第三方依赖**。

### 1. 安装全局命令 `rubbish-cleaner`（推荐）

```bash
# 方式 A：一键安装到 ~/.local/bin/rubbish-cleaner（零 pip 依赖，直接关联当前源码）
bash scripts/install-cli.sh

# 方式 B：直接通过模块运行（无需安装）
PYTHONPATH=src python3 -m rubbish_cleaner scan
```

### 2. 生成并编辑配置文件

```bash
PYTHONPATH=src python3 -m rubbish_cleaner init-config
# 配置文件位于 ~/.config/rubbish-cleaner/config.toml
```

### 3. 交互式 TUI 与命令行使用

直接运行 `rubbish-cleaner` 或 `rubbish-cleaner tui` 即可进入交互式终端界面：

```bash
# 启动交互式 TUI（1-5 常规垃圾，6 大文件，7 软件卸载）
rubbish-cleaner
rubbish-cleaner tui --tab large_files
rubbish-cleaner tui --tab apps

# 命令行预览与清理
rubbish-cleaner scan --verbose
rubbish-cleaner scan --category large_files
rubbish-cleaner clean
rubbish-cleaner logs

# 软件查看、孤立依赖与卸载
rubbish-cleaner apps list --source flatpak,aur
rubbish-cleaner apps orphans
rubbish-cleaner apps uninstall <软件名或包名> --purge-data --dry-run
```

### 4. 配置每日自动清理（systemd --user 定时器）

推荐先用 `--dry-run-service` 观察 1~2 天日志，确认规则符合预期后再切换为正式清理：

```bash
# 1) 仅生成 unit 文件（默认每天 03:30 执行，带 Persistent=true 开机补跑与低 IO/CPU 优先级）
PYTHONPATH=src python3 -m rubbish_cleaner install-timer

# 2) 一键生成并立即启用每日定时器
PYTHONPATH=src python3 -m rubbish_cleaner install-timer --on-calendar "*-*-* 03:30:00" --enable

# 或使用快捷脚本
bash scripts/install-systemd.sh "*-*-* 03:30:00"

# 查看定时器状态与下次触发时间
PYTHONPATH=src python3 -m rubbish_cleaner timer-status

# 查看 systemd 日志
journalctl --user -u rubbish-cleaner.service -n 50

# 停用并卸载定时器
PYTHONPATH=src python3 -m rubbish_cleaner uninstall-timer
```

---

## 运行测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
