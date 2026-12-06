"""Project build artifacts cleaner with project marker & activity verification."""

from __future__ import annotations

import os
from pathlib import Path

from ..models import CleanCandidate
from ..safety import get_latest_mtime, get_path_size, is_protected_path, is_whitelisted
from .base import BaseCleaner

# Artifact and VCS directories ignored when computing a project's source-code activity.
_ACTIVITY_IGNORE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "target",
    "node_modules",
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".turbo",
    ".parcel-cache",
    ".svelte-kit",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".gradle",
    "bin",
    "obj",
    ".venv",
    "venv",
}

_NODE_BUILD_DIRS = (
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".turbo",
    ".parcel-cache",
    ".svelte-kit",
)

_PYTHON_CACHE_DIRS = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
}


class BuildArtifactsCleaner(BaseCleaner):
    category = "build_artifacts"

    def is_enabled(self) -> bool:
        return self.config.build_artifacts.enabled

    def scan(self) -> list[CleanCandidate]:
        cfg = self.config.build_artifacts
        whitelist = self.config.general.whitelist
        candidates: list[CleanCandidate] = []
        seen: set[Path] = set()
        skip_names = set(cfg.skip_dir_names)

        for root in cfg.roots:
            if not root.is_dir():
                continue
            self._walk_projects(root, 0, cfg.max_depth, skip_names, whitelist, seen, candidates)

        candidates.sort(key=lambda c: c.size_bytes, reverse=True)
        return candidates

    def _walk_projects(
        self,
        current: Path,
        depth: int,
        max_depth: int,
        skip_names: set[str],
        whitelist: list[str],
        seen: set[Path],
        out: list[CleanCandidate],
    ) -> None:
        if depth > max_depth:
            return
        if is_whitelisted(current, whitelist):
            return

        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            return

        child_files = {e.name for e in entries if e.is_file(follow_symlinks=False)}
        child_dirs = {
            e.name: Path(e.path)
            for e in entries
            if e.is_dir(follow_symlinks=False) and not e.is_symlink()
        }

        cfg = self.config.build_artifacts
        matched_artifact_names: set[str] = set()
        activity_cache: dict[str, float] = {}

        def project_idle_days() -> float:
            if "days" not in activity_cache:
                latest_src = get_latest_mtime(current, ignore_dir_names=_ACTIVITY_IGNORE_DIRS)
                activity_cache["days"] = max(0.0, (self.now - latest_src) / 86400.0)
            return activity_cache["days"]

        def consider_artifact(
            dir_name: str,
            rule: str,
            label: str,
            min_idle_days: int,
        ) -> None:
            artifact_path = child_dirs.get(dir_name)
            if artifact_path is None:
                return
            matched_artifact_names.add(dir_name)
            if is_protected_path(artifact_path, home=self.home) or is_whitelisted(artifact_path, whitelist):
                return
            resolved = artifact_path.resolve()
            if resolved in seen:
                return

            # Both project source files AND the artifact itself must be idle for min_idle_days
            proj_idle = project_idle_days()
            artifact_latest = get_latest_mtime(artifact_path)
            artifact_idle = max(0.0, (self.now - artifact_latest) / 86400.0)
            effective_idle = min(proj_idle, artifact_idle)
            if effective_idle < min_idle_days:
                return

            size = get_path_size(artifact_path)
            if size == 0:
                return

            seen.add(resolved)
            out.append(
                CleanCandidate(
                    category=self.category,
                    rule=rule,
                    path=artifact_path,
                    size_bytes=size,
                    age_days=effective_idle,
                    reason=f"{label} (project idle {effective_idle:.1f}d >= {min_idle_days}d)",
                    action=self.config.general.mode,
                    is_dir=True,
                )
            )

        # 1. Rust: Cargo.toml -> target/
        if cfg.clean_rust_target and "Cargo.toml" in child_files:
            consider_artifact("target", "rust_target", "Rust target/", cfg.project_idle_days)

        # 2. Node.js: package.json -> node_modules/ & build outputs
        if "package.json" in child_files:
            if cfg.clean_node_modules:
                consider_artifact(
                    "node_modules",
                    "node_modules",
                    "Node.js node_modules/",
                    cfg.node_modules_idle_days,
                )
            if cfg.clean_node_build:
                for bdir in _NODE_BUILD_DIRS:
                    consider_artifact(
                        bdir,
                        "node_build",
                        f"Node.js {bdir}/",
                        cfg.project_idle_days,
                    )

        # 3. CMake: CMakeLists.txt -> build/ & cmake-build-*
        if cfg.clean_cmake_build and "CMakeLists.txt" in child_files:
            for dname in list(child_dirs):
                if dname == "build" or dname.startswith("cmake-build-"):
                    consider_artifact(
                        dname,
                        "cmake_build",
                        f"CMake {dname}/",
                        cfg.project_idle_days,
                    )

        # 4. JVM: Maven (pom.xml -> target/) and Gradle (build.gradle* -> build/, .gradle/)
        if cfg.clean_jvm_build:
            if "pom.xml" in child_files:
                consider_artifact("target", "maven_target", "Maven target/", cfg.project_idle_days)
            if "build.gradle" in child_files or "build.gradle.kts" in child_files:
                consider_artifact("build", "gradle_build", "Gradle build/", cfg.project_idle_days)
                consider_artifact(".gradle", "gradle_local", "Gradle .gradle/", cfg.project_idle_days)

        # 5. .NET: *.csproj / *.fsproj -> bin/, obj/
        if cfg.clean_dotnet_build and any(f.endswith((".csproj", ".fsproj")) for f in child_files):
            consider_artifact("bin", "dotnet_bin", ".NET bin/", cfg.project_idle_days)
            consider_artifact("obj", "dotnet_obj", ".NET obj/", cfg.project_idle_days)

        # 6. Python caches: __pycache__, .pytest_cache, .mypy_cache, .ruff_cache, .tox
        if cfg.clean_python_caches:
            for pname in _PYTHON_CACHE_DIRS:
                if pname in child_dirs:
                    consider_artifact(
                        pname,
                        "python_cache",
                        f"Python {pname}/",
                        cfg.python_cache_idle_days,
                    )

        # Recurse into non-artifact, non-skipped subdirectories
        if depth < max_depth:
            for dname, dpath in sorted(child_dirs.items()):
                if dname in skip_names or dname in matched_artifact_names:
                    continue
                # Avoid descending into giant dependency/build trees even if disabled
                if dname in ("node_modules", "target", ".git"):
                    continue
                self._walk_projects(dpath, depth + 1, max_depth, skip_names, whitelist, seen, out)
