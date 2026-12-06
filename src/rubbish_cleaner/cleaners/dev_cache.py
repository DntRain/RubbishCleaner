"""Developer package manager and toolchain cache cleaner."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from ..config import xdg_cache_home, xdg_data_home
from ..models import CleanCandidate
from ..safety import get_latest_mtime, get_path_size, is_protected_path, is_whitelisted
from .base import BaseCleaner


class DevCacheCleaner(BaseCleaner):
    category = "dev_cache"

    def is_enabled(self) -> bool:
        return self.config.dev_cache.enabled

    def scan(self) -> list[CleanCandidate]:
        cfg = self.config.dev_cache
        whitelist = self.config.general.whitelist
        candidates: list[CleanCandidate] = []
        cache_home = xdg_cache_home()
        data_home = xdg_data_home()

        if cfg.clean_pip:
            pip_root = cache_home / "pip"
            for sub in ("http", "http-v2", "wheels"):
                self._check_dir(pip_root / sub, "pip_cache", "pip cache", whitelist, candidates)

        if cfg.clean_uv:
            self._check_dir(cache_home / "uv", "uv_cache", "uv cache", whitelist, candidates)

        if cfg.clean_npm:
            self._check_dir(self.home / ".npm" / "_cacache", "npm_cache", "npm cache", whitelist, candidates)

        if cfg.clean_yarn:
            self._check_dir(cache_home / "yarn", "yarn_cache", "yarn cache", whitelist, candidates)

        if cfg.clean_pnpm:
            self._check_dir(cache_home / "pnpm", "pnpm_cache", "pnpm cache", whitelist, candidates)
            self._check_dir(data_home / "pnpm" / "store", "pnpm_store", "pnpm store", whitelist, candidates)

        if cfg.clean_cargo:
            self._scan_cargo_cache(whitelist, candidates)

        if cfg.clean_go_build:
            go_cache = Path(os.environ.get("GOCACHE", str(cache_home / "go-build"))).expanduser()
            self._check_dir(go_cache, "go_build_cache", "Go build cache", whitelist, candidates)

        if cfg.clean_gradle:
            self._check_dir(self.home / ".gradle" / "caches", "gradle_cache", "Gradle cache", whitelist, candidates)

        for custom_dir in cfg.custom_cache_dirs:
            self._check_dir(custom_dir, "custom_dev_cache", f"Custom cache ({custom_dir.name})", whitelist, candidates)

        if cfg.clean_docker_builder and shutil.which("docker"):
            candidates.append(
                CleanCandidate(
                    category=self.category,
                    rule="docker_builder_prune",
                    path=Path("/var/lib/docker/buildkit"),
                    size_bytes=0,
                    age_days=0.0,
                    reason=f"Prune Docker builder cache older than {cfg.docker_until}",
                    action="command",
                    command=["docker", "builder", "prune", "-f", "--filter", f"until={cfg.docker_until}"],
                )
            )

        candidates.sort(key=lambda c: c.size_bytes, reverse=True)
        return candidates

    def _check_dir(
        self,
        target: Path,
        rule: str,
        label: str,
        whitelist: list[str],
        out: list[CleanCandidate],
    ) -> None:
        if not target.is_dir() or target.is_symlink():
            return
        if is_protected_path(target, home=self.home) or is_whitelisted(target, whitelist):
            return

        latest = get_latest_mtime(target)
        age_days = max(0.0, (self.now - latest) / 86400.0)
        if age_days < self.config.dev_cache.min_age_days:
            return

        size = get_path_size(target)
        if size == 0:
            return

        out.append(
            CleanCandidate(
                category=self.category,
                rule=rule,
                path=target,
                size_bytes=size,
                age_days=age_days,
                reason=f"{label} idle for {age_days:.1f}d (>= {self.config.dev_cache.min_age_days}d)",
                action=self.config.general.mode,
                is_dir=True,
            )
        )

    def _scan_cargo_cache(self, whitelist: list[str], out: list[CleanCandidate]) -> None:
        """Scan individual stale crates in ~/.cargo/registry/{cache,src} and git checkouts."""
        cargo_home = Path(os.environ.get("CARGO_HOME", str(self.home / ".cargo"))).expanduser()
        min_age = self.config.dev_cache.min_age_days

        # ~/.cargo/registry/cache/<index>/<crate>.crate and ~/.cargo/registry/src/<index>/<crate-dir>
        for sub_name, rule in (("cache", "cargo_registry_cache"), ("src", "cargo_registry_src")):
            base = cargo_home / "registry" / sub_name
            if not base.is_dir():
                continue
            try:
                index_dirs = list(base.iterdir())
            except OSError:
                continue
            for idx_dir in index_dirs:
                if not idx_dir.is_dir() or idx_dir.is_symlink():
                    continue
                try:
                    entries = list(idx_dir.iterdir())
                except OSError:
                    continue
                for entry in entries:
                    if is_protected_path(entry, home=self.home) or is_whitelisted(entry, whitelist):
                        continue
                    latest = get_latest_mtime(entry)
                    age_days = max(0.0, (self.now - latest) / 86400.0)
                    if age_days < min_age:
                        continue
                    size = get_path_size(entry)
                    if size == 0:
                        continue
                    out.append(
                        CleanCandidate(
                            category=self.category,
                            rule=rule,
                            path=entry,
                            size_bytes=size,
                            age_days=age_days,
                            reason=f"Cargo {sub_name} crate idle for {age_days:.1f}d (>= {min_age}d)",
                            action=self.config.general.mode,
                            is_dir=entry.is_dir() and not entry.is_symlink(),
                        )
                    )

        # ~/.cargo/git/checkouts/<repo>
        git_checkouts = cargo_home / "git" / "checkouts"
        if git_checkouts.is_dir():
            try:
                repos = list(git_checkouts.iterdir())
            except OSError:
                repos = []
            for repo in repos:
                self._check_dir(repo, "cargo_git_checkout", "Cargo git checkout", whitelist, out)
