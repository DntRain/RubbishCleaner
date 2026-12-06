"""Safety guards, path measurements, Trash handling, and safe execution."""

from __future__ import annotations

import fnmatch
import os
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .config import DeletionMode, xdg_data_home
from .models import ActionResult, CleanCandidate

# System-critical paths that must NEVER be deleted regardless of config.
_SYSTEM_PROTECTED_ROOTS = (
    Path("/"),
    Path("/bin"),
    Path("/boot"),
    Path("/dev"),
    Path("/etc"),
    Path("/home"),
    Path("/lib"),
    Path("/lib64"),
    Path("/opt"),
    Path("/proc"),
    Path("/root"),
    Path("/run"),
    Path("/sbin"),
    Path("/srv"),
    Path("/sys"),
    Path("/usr"),
    Path("/var"),
)


def _normalize(path: Path) -> Path:
    """Normalize a path without following the final symlink."""
    expanded = Path(os.path.expandvars(str(path))).expanduser()
    # Resolve parent so symlinks like /var/run or ~/... are canonicalized,
    # while preserving the final path component if it is itself a symlink.
    if expanded.is_symlink():
        return expanded.parent.resolve() / expanded.name
    try:
        return expanded.resolve()
    except OSError:
        return expanded.absolute()


def protected_paths(home: Path | None = None) -> set[Path]:
    """Return the set of absolute paths that can never be deleted directly."""
    home_dir = (home or Path.home()).resolve()
    result: set[Path] = set()
    for p in _SYSTEM_PROTECTED_ROOTS:
        try:
            result.add(p.resolve())
        except OSError:
            result.add(p)
        result.add(p)

    # Also protect the user's home directory and essential top-level dotfiles/dirs
    for p in (
        home_dir,
        home_dir / ".ssh",
        home_dir / ".gnupg",
        home_dir / ".config",
        home_dir / ".local",
        home_dir / ".local" / "share",
        home_dir / ".local" / "bin",
        home_dir / ".cache",
        home_dir / "Downloads",
        home_dir / "Documents",
        home_dir / "Desktop",
        home_dir / "Projects",
    ):
        result.add(p)
        try:
            result.add(p.resolve())
        except OSError:
            pass
    return result


def is_protected_path(path: Path, home: Path | None = None) -> bool:
    """Check whether `path` is a protected system or essential user directory."""
    norm = _normalize(path)
    protected = protected_paths(home)
    if norm in protected:
        return True

    # Never allow deleting anything inside ~/.ssh or ~/.gnupg
    home_dir = (home or Path.home()).resolve()
    for sensitive in (home_dir / ".ssh", home_dir / ".gnupg"):
        try:
            norm.relative_to(sensitive)
            return True
        except ValueError:
            pass

    return False


def is_whitelisted(path: Path, patterns: list[str]) -> bool:
    """Return True if `path` matches any whitelist entry (exact, ancestor, or glob)."""
    if not patterns:
        return False

    norm = _normalize(path)
    norm_str = str(norm)
    name = norm.name

    for raw in patterns:
        raw = raw.strip()
        if not raw:
            continue
        expanded = os.path.expandvars(os.path.expanduser(raw))

        # Glob pattern check
        if any(ch in expanded for ch in "*?[]"):
            if fnmatch.fnmatch(norm_str, expanded) or fnmatch.fnmatch(name, expanded):
                return True
            continue

        # Exact or ancestor directory check
        target = _normalize(Path(expanded))
        if norm == target:
            return True
        try:
            norm.relative_to(target)
            return True
        except ValueError:
            pass

    return False


def get_path_size(path: Path) -> int:
    """Safely compute size in bytes of a file or directory without following symlinks."""
    try:
        st = path.lstat()
    except OSError:
        return 0

    if path.is_symlink() or not path.is_dir():
        return st.st_size

    total = 0
    stack: list[Path] = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            total += entry.stat(follow_symlinks=False).st_size
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def get_age_days(path: Path, now: float | None = None) -> float:
    """Return age in days based on lstat mtime."""
    now_ts = time.time() if now is None else now
    try:
        mtime = path.lstat().st_mtime
    except OSError:
        return 0.0
    return max(0.0, (now_ts - mtime) / 86400.0)


def get_latest_mtime(
    root: Path,
    ignore_dir_names: set[str] | None = None,
    max_entries: int = 5000,
) -> float:
    """Find the most recent mtime under `root`, ignoring specified subdirectories."""
    ignore = ignore_dir_names or set()
    try:
        latest = root.lstat().st_mtime
    except OSError:
        return time.time()

    if not root.is_dir() or root.is_symlink():
        return latest

    visited = 0
    stack: list[Path] = [root]
    while stack and visited < max_entries:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    visited += 1
                    if visited > max_entries:
                        break
                    if entry.name in ignore:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if st.st_mtime > latest:
                            latest = st.st_mtime
                        if entry.is_dir(follow_symlinks=False) and not entry.is_symlink():
                            stack.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue
    return latest


def is_inside_trash(path: Path, trash_dir: Path | None = None) -> bool:
    """Return True if `path` resides inside the FreeDesktop Trash directory."""
    tdir = _normalize(trash_dir or (xdg_data_home() / "Trash"))
    norm = _normalize(path)
    try:
        norm.relative_to(tdir)
        return True
    except ValueError:
        return False


def _move_to_xdg_trash_python(path: Path, trash_dir: Path | None = None) -> Path:
    """Pure-Python FreeDesktop.org Trash spec fallback."""
    tdir = (trash_dir or (xdg_data_home() / "Trash")).expanduser()
    files_dir = tdir / "files"
    info_dir = tdir / "info"
    files_dir.mkdir(parents=True, exist_ok=True)
    info_dir.mkdir(parents=True, exist_ok=True)

    original = _normalize(path)
    base_name = path.name
    dest_name = base_name
    counter = 1
    while (files_dir / dest_name).exists() or (info_dir / f"{dest_name}.trashinfo").exists():
        stem = path.stem if not path.is_dir() else base_name
        suffix = path.suffix if not path.is_dir() else ""
        dest_name = f"{stem}_{counter}{suffix}"
        counter += 1

    dest_path = files_dir / dest_name
    info_path = info_dir / f"{dest_name}.trashinfo"
    deletion_date = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    encoded_path = quote(str(original), safe="/")
    trashinfo_content = (
        "[Trash Info]\n"
        f"Path={encoded_path}\n"
        f"DeletionDate={deletion_date}\n"
    )

    info_path.write_text(trashinfo_content, encoding="utf-8")
    try:
        shutil.move(str(path), str(dest_path))
    except Exception:
        info_path.unlink(missing_ok=True)
        raise
    return dest_path


def move_to_trash(path: Path, trash_dir: Path | None = None) -> str:
    """Move a file or directory to Trash following the FreeDesktop.org Trash spec.

    Uses atomic pure-Python XDG Trash when on the same filesystem (fast & works
    reliably in headless systemd timers without D-Bus), and prefers `gio trash`
    for cross-mount paths (e.g., external drives) when available.
    """
    tdir = (trash_dir or (xdg_data_home() / "Trash")).expanduser()
    same_fs = False
    try:
        tdir.mkdir(parents=True, exist_ok=True)
        same_fs = path.lstat().st_dev == tdir.stat().st_dev
    except OSError:
        same_fs = False

    use_gio = (
        not same_fs
        and trash_dir is None
        and not os.environ.get("RUBBISH_CLEANER_NO_GIO")
        and shutil.which("gio") is not None
    )
    if use_gio:
        proc = subprocess.run(
            ["gio", "trash", "--", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return "moved to Trash via gio"
    dest = _move_to_xdg_trash_python(path, trash_dir=trash_dir)
    return f"moved to Trash ({dest})"


def delete_permanently(path: Path) -> str:
    """Permanently delete a file, symlink, or directory."""
    if path.is_symlink() or not path.is_dir():
        path.unlink()
        return "permanently deleted file"

    def _handle_readonly(func: object, target: str, _exc: object) -> None:
        try:
            os.chmod(target, 0o700)
            if callable(func):
                func(target)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_handle_readonly)
    return "permanently deleted directory"


def execute_candidate(
    candidate: CleanCandidate,
    mode: DeletionMode,
    dry_run: bool,
    whitelist: list[str],
    trash_dir: Path | None = None,
    home: Path | None = None,
) -> ActionResult:
    """Safely execute or simulate cleanup for a single candidate."""
    if candidate.action == "command":
        if not candidate.command:
            return ActionResult(candidate, "skipped", 0, "empty command")
        if dry_run:
            return ActionResult(
                candidate,
                "dry_run",
                0,
                f"would run: {' '.join(candidate.command)}",
            )
        try:
            proc = subprocess.run(
                candidate.command,
                capture_output=True,
                text=True,
                check=False,
                timeout=300,
            )
            if proc.returncode == 0:
                output = (proc.stdout or proc.stderr).strip().splitlines()
                summary = output[-1] if output else "command succeeded"
                return ActionResult(candidate, "cleaned", candidate.size_bytes, summary)
            err = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
            return ActionResult(candidate, "error", 0, err)
        except Exception as exc:
            return ActionResult(candidate, "error", 0, str(exc))

    target = candidate.path
    if is_protected_path(target, home=home):
        return ActionResult(candidate, "skipped", 0, "blocked by protected-path guard")
    if is_whitelisted(target, whitelist):
        return ActionResult(candidate, "skipped", 0, "matched whitelist")
    if not target.exists() and not target.is_symlink():
        return ActionResult(candidate, "skipped", 0, "path no longer exists")

    # Determine effective action: items already inside Trash or explicitly marked "delete"
    # must be permanently deleted rather than re-trashed.
    effective_action: DeletionMode
    if candidate.action == "delete" or is_inside_trash(target, trash_dir=trash_dir):
        effective_action = "delete"
    else:
        effective_action = mode

    if dry_run:
        return ActionResult(
            candidate,
            "dry_run",
            0,
            f"would {effective_action}",
        )

    try:
        if effective_action == "trash":
            detail = move_to_trash(target, trash_dir=trash_dir)
        else:
            detail = delete_permanently(target)
        # If cleaning a Trash file, also remove its companion .trashinfo metadata
        if is_inside_trash(target, trash_dir=trash_dir):
            tdir = (trash_dir or (xdg_data_home() / "Trash")).expanduser()
            info_file = tdir / "info" / f"{target.name}.trashinfo"
            if info_file.exists():
                info_file.unlink(missing_ok=True)
        return ActionResult(candidate, "cleaned", candidate.size_bytes, detail)
    except Exception as exc:
        return ActionResult(candidate, "error", 0, str(exc))
