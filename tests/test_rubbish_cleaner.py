"""Unit and integration tests for RubbishCleaner."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from rubbish_cleaner.apps import (
    InstalledApp,
    find_leftover_paths,
    parse_flatpak_output,
    parse_human_size,
    parse_pacman_qi_output,
    scan_appimages,
    uninstall_apps,
)
from rubbish_cleaner.cli import main as cli_main
from rubbish_cleaner.config import AppConfig, DEFAULT_CONFIG_TOML, append_to_whitelist, load_config
from rubbish_cleaner.runner import run_cleanup, scan_all
from rubbish_cleaner.safety import (
    execute_candidate,
    is_protected_path,
    is_whitelisted,
    move_to_trash,
)
from rubbish_cleaner.models import CleanCandidate
from rubbish_cleaner.systemd_timer import install_systemd_timer, uninstall_systemd_timer
from rubbish_cleaner.tui import (
    TuiState,
    display_width,
    pad_display,
    shorten_home,
    truncate_display,
)


def _set_mtime_days_ago(path: Path, days: float, now: float) -> None:
    ts = now - days * 86400.0
    os.utime(path, (ts, ts))


def _set_tree_mtime_days_ago(root: Path, days: float, now: float) -> None:
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        dp = Path(dirpath)
        for fname in filenames:
            _set_mtime_days_ago(dp / fname, days, now)
        for dname in dirnames:
            _set_mtime_days_ago(dp / dname, days, now)
    _set_mtime_days_ago(root, days, now)


class SafetyTests(unittest.TestCase):
    def test_protected_paths_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            fake_home.mkdir()
            (fake_home / ".ssh").mkdir()
            (fake_home / ".ssh" / "id_rsa").write_text("secret", encoding="utf-8")

            self.assertTrue(is_protected_path(Path("/"), home=fake_home))
            self.assertTrue(is_protected_path(Path("/etc"), home=fake_home))
            self.assertTrue(is_protected_path(fake_home, home=fake_home))
            self.assertTrue(is_protected_path(fake_home / ".ssh", home=fake_home))
            self.assertTrue(is_protected_path(fake_home / ".ssh" / "id_rsa", home=fake_home))

            normal = fake_home / "Downloads" / "old.iso"
            self.assertFalse(is_protected_path(normal, home=fake_home))

    def test_whitelist_exact_ancestor_and_glob(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            keep_dir = root / "keep_project"
            keep_dir.mkdir()
            nested = keep_dir / "target" / "debug"
            nested.mkdir(parents=True)
            special_file = root / "my-important-keep-file.zip"
            special_file.write_text("x", encoding="utf-8")
            other_file = root / "junk.zip"
            other_file.write_text("x", encoding="utf-8")

            wl = [str(keep_dir), "*keep-file*"]
            self.assertTrue(is_whitelisted(keep_dir, wl))
            self.assertTrue(is_whitelisted(nested, wl))
            self.assertTrue(is_whitelisted(special_file, wl))
            self.assertFalse(is_whitelisted(other_file, wl))

    def test_trash_move_and_trashinfo_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trash_dir = root / "Trash"
            target = root / "old_installer.deb"
            target.write_bytes(b"hello world")

            with mock.patch.dict(os.environ, {"RUBBISH_CLEANER_NO_GIO": "1"}):
                move_to_trash(target, trash_dir=trash_dir)

            self.assertFalse(target.exists())
            trashed_file = trash_dir / "files" / "old_installer.deb"
            trashinfo = trash_dir / "info" / "old_installer.deb.trashinfo"
            self.assertTrue(trashed_file.is_file())
            self.assertTrue(trashinfo.is_file())
            info_text = trashinfo.read_text(encoding="utf-8")
            self.assertIn("[Trash Info]", info_text)
            self.assertIn("Path=", info_text)
            self.assertIn("DeletionDate=", info_text)

    def test_execute_candidate_blocks_protected_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            ssh_dir = fake_home / ".ssh"
            ssh_dir.mkdir(parents=True)
            key = ssh_dir / "id_ed25519"
            key.write_text("key", encoding="utf-8")

            cand = CleanCandidate(
                category="system_cache",
                rule="test",
                path=key,
                size_bytes=3,
                age_days=100.0,
                reason="test",
                action="delete",
            )
            res = execute_candidate(cand, "delete", dry_run=False, whitelist=[], home=fake_home)
            self.assertEqual(res.status, "skipped")
            self.assertTrue(key.exists())


class CleanerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.now = time.time()
        self.fake_home = self.root / "home"
        self.fake_home.mkdir()

        self.cfg = AppConfig()
        self.cfg.general.whitelist = []
        self.cfg.general.log_dir = self.root / "logs"
        # Isolate all paths inside self.root so tests never touch the real home dir
        self.cfg.system_cache.user_cache_dir = self.fake_home / ".cache"
        self.cfg.system_cache.trash_dir = self.fake_home / ".local" / "share" / "Trash"
        self.cfg.system_cache.tmp_dir = self.root / "tmp"
        self.cfg.system_cache.aur_cache_dirs = [self.fake_home / ".cache" / "yay"]
        self.cfg.system_cache.vacuum_user_journal = False
        self.cfg.system_cache.run_paccache = False

        self.cfg.installers.directories = [self.fake_home / "Downloads"]
        self.cfg.dev_cache.enabled = False
        self.cfg.build_artifacts.roots = [self.fake_home / "Projects"]
        self.cfg.large_files.enabled = False

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_system_cache_installers_and_trash_purge(self) -> None:
        # User cache: one stale app cache, one recent, one excluded
        cache_dir = self.cfg.system_cache.user_cache_dir
        stale_cache = cache_dir / "old-app"
        stale_cache.mkdir(parents=True)
        (stale_cache / "blob.bin").write_bytes(b"a" * 2048)
        _set_tree_mtime_days_ago(stale_cache, 20, self.now)

        fresh_cache = cache_dir / "active-app"
        fresh_cache.mkdir(parents=True)
        (fresh_cache / "blob.bin").write_bytes(b"b" * 1024)
        _set_tree_mtime_days_ago(fresh_cache, 2, self.now)

        excluded_cache = cache_dir / "fontconfig"
        excluded_cache.mkdir(parents=True)
        (excluded_cache / "fonts.cache").write_bytes(b"c" * 1024)
        _set_tree_mtime_days_ago(excluded_cache, 60, self.now)

        # Trash: one expired item -> must be permanently deleted even in trash mode
        trash_files = self.cfg.system_cache.trash_dir / "files"
        trash_info = self.cfg.system_cache.trash_dir / "info"
        trash_files.mkdir(parents=True)
        trash_info.mkdir(parents=True)
        old_trashed = trash_files / "ancient.log"
        old_trashed.write_bytes(b"z" * 512)
        _set_mtime_days_ago(old_trashed, 30, self.now)
        (trash_info / "ancient.log.trashinfo").write_text(
            "[Trash Info]\nPath=/tmp/ancient.log\nDeletionDate=2025-01-01T00:00:00\n",
            encoding="utf-8",
        )

        # Installers in Downloads: one old .pkg.tar.zst, one recent .iso, one non-installer .pdf
        dl = self.fake_home / "Downloads"
        dl.mkdir(parents=True)
        old_pkg = dl / "foo-1.0-x86_64.pkg.tar.zst"
        old_pkg.write_bytes(b"x" * 4096)
        _set_mtime_days_ago(old_pkg, 25, self.now)

        new_iso = dl / "arch.iso"
        new_iso.write_bytes(b"y" * 4096)
        _set_mtime_days_ago(new_iso, 3, self.now)

        doc = dl / "manual.pdf"
        doc.write_bytes(b"p" * 4096)
        _set_mtime_days_ago(doc, 60, self.now)

        # Dry-run scan
        candidates = scan_all(self.cfg, now=self.now, home=self.fake_home)
        found_paths = {c.path for c in candidates}
        self.assertIn(stale_cache, found_paths)
        self.assertIn(old_trashed, found_paths)
        self.assertIn(old_pkg, found_paths)
        self.assertNotIn(fresh_cache, found_paths)
        self.assertNotIn(excluded_cache, found_paths)
        self.assertNotIn(new_iso, found_paths)
        self.assertNotIn(doc, found_paths)

        # Execute in trash mode
        with mock.patch.dict(os.environ, {"RUBBISH_CLEANER_NO_GIO": "1"}):
            summary = run_cleanup(self.cfg, dry_run=False, mode="trash", now=self.now, home=self.fake_home)

        self.assertEqual(summary.error_count, 0)
        self.assertEqual(summary.cleaned_count, 3)
        self.assertFalse(stale_cache.exists())
        self.assertFalse(old_pkg.exists())
        # Old trash file & its .trashinfo were permanently removed
        self.assertFalse(old_trashed.exists())
        self.assertFalse((trash_info / "ancient.log.trashinfo").exists())
        # Trashed installer is now in Trash/files
        self.assertTrue((trash_files / "foo-1.0-x86_64.pkg.tar.zst").exists())
        # Fresh / non-installer / excluded items remain untouched
        self.assertTrue(fresh_cache.exists())
        self.assertTrue(excluded_cache.exists())
        self.assertTrue(new_iso.exists())
        self.assertTrue(doc.exists())

    def test_build_artifacts_marker_and_active_project_protection(self) -> None:
        projects = self.fake_home / "Projects"

        # 1. Idle Rust project -> target/ SHOULD be cleaned
        idle_rust = projects / "idle-rust"
        (idle_rust / "src").mkdir(parents=True)
        (idle_rust / "Cargo.toml").write_text("[package]\nname='idle'\n", encoding="utf-8")
        (idle_rust / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
        (idle_rust / "target" / "debug").mkdir(parents=True)
        (idle_rust / "target" / "debug" / "idle").write_bytes(b"0" * 8192)
        _set_tree_mtime_days_ago(idle_rust, 25, self.now)

        # 2. Active Rust project (target old, but src edited 1 day ago) -> MUST NOT be cleaned
        active_rust = projects / "active-rust"
        (active_rust / "src").mkdir(parents=True)
        (active_rust / "Cargo.toml").write_text("[package]\nname='active'\n", encoding="utf-8")
        (active_rust / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
        (active_rust / "target" / "debug").mkdir(parents=True)
        (active_rust / "target" / "debug" / "active").write_bytes(b"0" * 8192)
        _set_tree_mtime_days_ago(active_rust, 25, self.now)
        _set_mtime_days_ago(active_rust / "src" / "main.rs", 1, self.now)

        # 3. Non-Rust folder that happens to have a `target/` directory -> MUST NOT be cleaned
        random_folder = projects / "notes"
        (random_folder / "target").mkdir(parents=True)
        (random_folder / "target" / "goals.txt").write_text("important", encoding="utf-8")
        _set_tree_mtime_days_ago(random_folder, 60, self.now)

        # 4. Idle Node project (20 days idle): dist/ cleaned (>=14d), node_modules/ kept (<30d)
        node_proj = projects / "web-app"
        (node_proj / "dist").mkdir(parents=True)
        (node_proj / "node_modules" / "pkg").mkdir(parents=True)
        (node_proj / "package.json").write_text('{"name":"web"}', encoding="utf-8")
        (node_proj / "dist" / "bundle.js").write_bytes(b"1" * 4096)
        (node_proj / "node_modules" / "pkg" / "index.js").write_bytes(b"2" * 4096)
        _set_tree_mtime_days_ago(node_proj, 20, self.now)

        candidates = scan_all(
            self.cfg,
            categories=["build_artifacts"],
            now=self.now,
            home=self.fake_home,
        )
        found = {c.path for c in candidates}
        self.assertIn(idle_rust / "target", found)
        self.assertIn(node_proj / "dist", found)
        self.assertNotIn(active_rust / "target", found)
        self.assertNotIn(random_folder / "target", found)
        self.assertNotIn(node_proj / "node_modules", found)

    def test_dev_cache_cargo_and_pip(self) -> None:
        self.cfg.dev_cache.enabled = True
        self.cfg.dev_cache.min_age_days = 10

        cache_home = self.fake_home / ".cache"
        cargo_home = self.fake_home / ".cargo"

        pip_wheels = cache_home / "pip" / "wheels"
        pip_wheels.mkdir(parents=True)
        (pip_wheels / "demo.whl").write_bytes(b"w" * 1024)
        _set_tree_mtime_days_ago(pip_wheels, 20, self.now)

        crate_old = cargo_home / "registry" / "cache" / "index.crates.io-123" / "old-0.1.crate"
        crate_new = cargo_home / "registry" / "cache" / "index.crates.io-123" / "new-0.2.crate"
        crate_old.parent.mkdir(parents=True)
        crate_old.write_bytes(b"o" * 2048)
        crate_new.write_bytes(b"n" * 2048)
        _set_mtime_days_ago(crate_old, 25, self.now)
        _set_mtime_days_ago(crate_new, 2, self.now)

        with mock.patch.dict(
            os.environ,
            {
                "XDG_CACHE_HOME": str(cache_home),
                "XDG_DATA_HOME": str(self.fake_home / ".local" / "share"),
                "CARGO_HOME": str(cargo_home),
                "GOCACHE": str(cache_home / "go-build"),
            },
        ):
            candidates = scan_all(self.cfg, categories=["dev_cache"], now=self.now, home=self.fake_home)

        found = {c.path for c in candidates}
        self.assertIn(pip_wheels, found)
        self.assertIn(crate_old, found)
        self.assertNotIn(crate_new, found)


class ConfigCliAndTimerTests(unittest.TestCase):
    def test_default_config_toml_parses_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.toml"
            cfg_file.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
            cfg = load_config(cfg_file)
            self.assertEqual(cfg.general.mode, "trash")
            self.assertTrue(cfg.build_artifacts.enabled)
            self.assertEqual(cfg.source_path, cfg_file)

    def test_cli_init_config_scan_and_timer_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / "config.toml"
            unit_dir = root / "systemd"

            rc = cli_main(["init-config", "--path", str(cfg_file)])
            self.assertEqual(rc, 0)
            self.assertTrue(cfg_file.is_file())

            # Run scan with an isolated config pointing only to empty dirs
            isolated_cfg = root / "isolated.toml"
            isolated_cfg.write_text(
                f"""
[general]
mode = "trash"
log_dir = "{root / 'logs'}"

[system_cache]
enabled = false

[installers]
enabled = true
directories = ["{root / 'downloads'}"]
min_age_days = 1

[dev_cache]
enabled = false

[build_artifacts]
enabled = false
""",
                encoding="utf-8",
            )
            (root / "downloads").mkdir()
            old_zip = root / "downloads" / "sample.zip"
            old_zip.write_bytes(b"12345")
            _set_mtime_days_ago(old_zip, 5, time.time())

            rc = cli_main(["scan", "--config", str(isolated_cfg), "--json"])
            self.assertEqual(rc, 0)
            log_files = list((root / "logs").glob("run-*.json"))
            self.assertEqual(len(log_files), 1)
            logged = json.loads(log_files[0].read_text(encoding="utf-8"))
            self.assertEqual(logged["total_candidates"], 1)

            # Test systemd timer generation & removal in temp dir
            service_p, timer_p, _ = install_systemd_timer(
                unit_dir=unit_dir,
                on_calendar="*-*-* 04:00:00",
                config_path=isolated_cfg,
                enable=False,
            )
            self.assertTrue(service_p.is_file())
            self.assertTrue(timer_p.is_file())
            self.assertIn("OnCalendar=*-*-* 04:00:00", timer_p.read_text(encoding="utf-8"))
            self.assertIn("Persistent=true", timer_p.read_text(encoding="utf-8"))
            self.assertIn("clean --yes", service_p.read_text(encoding="utf-8"))

            with mock.patch("shutil.which", return_value=None):
                msg = uninstall_systemd_timer(unit_dir=unit_dir)
            self.assertIn("已停用并删除", msg)
            self.assertFalse(service_p.exists())
            self.assertFalse(timer_p.exists())


class TuiAndWhitelistTests(unittest.TestCase):
    def test_cjk_display_width_and_truncation(self) -> None:
        self.assertEqual(display_width("abc"), 3)
        self.assertEqual(display_width("中文"), 4)
        self.assertEqual(display_width("a中b"), 4)
        clipped = truncate_display("发票汇总_非常长的文件名.zip", 10)
        self.assertLessEqual(display_width(clipped), 10)
        self.assertTrue(clipped.endswith("…"))
        padded = pad_display("测试", 8)
        self.assertEqual(display_width(padded), 8)

    def test_tui_state_filtering_sorting_and_selection(self) -> None:
        cfg = AppConfig()
        c1 = CleanCandidate("build_artifacts", "rust_target", Path("/home/u/Projects/a/target"), 500, 10.0, "r1")
        c2 = CleanCandidate("installers", "old_installer", Path("/home/u/Downloads/b.iso"), 1000, 30.0, "r2")
        c3 = CleanCandidate("system_cache", "user_cache", Path("/home/u/.cache/c"), 200, 50.0, "r3")

        state = TuiState(config=cfg, mode="trash", candidates=[c1, c2, c3])

        # Default sort is by size descending: c2, c1, c3
        self.assertEqual([c.path.name for c in state.visible_candidates()], ["b.iso", "target", "c"])

        # Cycle sort -> age descending: c3 (50d), c2 (30d), c1 (10d)
        state.cycle_sort()
        self.assertEqual([c.path.name for c in state.visible_candidates()], ["c", "b.iso", "target"])

        # Toggle selection on current item (c3)
        state.toggle_current()
        self.assertEqual(state.selected_stats(), (1, 200))

        # Switch tab to installers (index 2) and toggle all visible
        state.active_tab = 2
        self.assertEqual(len(state.visible_candidates()), 1)
        state.toggle_all_visible()
        self.assertEqual(state.selected_stats(), (2, 1200))

        # Search filter on All tab
        state.active_tab = 0
        state.search_query = "target"
        self.assertEqual([c.path.name for c in state.visible_candidates()], ["target"])

        # Mode toggle
        state.toggle_mode()
        self.assertEqual(state.mode, "delete")

        # Home shortening
        self.assertEqual(shorten_home(Path("/home/u/Projects/a"), home=Path("/home/u")), "~/Projects/a")

    def test_append_to_whitelist_multiline_and_singleline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Multi-line default config
            cfg_file = Path(tmp) / "config.toml"
            cfg_file.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
            append_to_whitelist("~/Downloads/发票汇总.zip", cfg_file)
            loaded = load_config(cfg_file)
            self.assertIn("~/Downloads/发票汇总.zip", loaded.general.whitelist)

            # Duplicate append should be a no-op
            before = cfg_file.read_text(encoding="utf-8")
            append_to_whitelist("~/Downloads/发票汇总.zip", cfg_file)
            self.assertEqual(cfg_file.read_text(encoding="utf-8"), before)

            # Single-line whitelist
            single_file = Path(tmp) / "single.toml"
            single_file.write_text('[general]\nwhitelist = ["~/.ssh"]\n', encoding="utf-8")
            append_to_whitelist("~/Projects/keep", single_file)
            loaded2 = load_config(single_file)
            self.assertEqual(loaded2.general.whitelist, ["~/.ssh", "~/Projects/keep"])


class LargeFilesAndAppsTests(unittest.TestCase):
    def test_large_files_manual_only_safety_and_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            videos = fake_home / "Videos"
            videos.mkdir(parents=True)
            big_file = videos / "movie.mkv"
            big_file.write_bytes(b"0" * (2 * 1024 * 1024))  # 2 MiB
            small_file = videos / "clip.mkv"
            small_file.write_bytes(b"1" * 1024)
            # Ignored dir (.git) should be skipped even if it has huge packfile
            git_dir = fake_home / "repo" / ".git"
            git_dir.mkdir(parents=True)
            (git_dir / "huge.pack").write_bytes(b"2" * (2 * 1024 * 1024))

            cfg = AppConfig()
            cfg.general.whitelist = []
            cfg.system_cache.enabled = False
            cfg.installers.enabled = False
            cfg.dev_cache.enabled = False
            cfg.build_artifacts.enabled = False
            cfg.large_files.enabled = True
            cfg.large_files.auto_clean = False
            cfg.large_files.directories = [fake_home]
            cfg.large_files.min_size_mb = 1

            # 1. Dry-run scan SHOULD include large_files for manual review
            scan_summary = run_cleanup(cfg, dry_run=True, home=fake_home)
            found_paths = {r.candidate.path for r in scan_summary.results}
            self.assertIn(big_file, found_paths)
            self.assertNotIn(small_file, found_paths)
            self.assertNotIn(git_dir / "huge.pack", found_paths)

            # 2. Unattended auto clean (dry_run=False, categories=None) MUST skip large_files!
            auto_summary = run_cleanup(cfg, dry_run=False, mode="delete", home=fake_home)
            self.assertEqual(auto_summary.cleaned_count, 0)
            self.assertTrue(big_file.exists())

            # 3. Explicit --category large_files cleans it when requested
            explicit = run_cleanup(cfg, dry_run=False, mode="delete", categories=["large_files"], home=fake_home)
            self.assertEqual(explicit.cleaned_count, 1)
            self.assertFalse(big_file.exists())

    def test_parse_human_size_pacman_and_flatpak(self) -> None:
        self.assertEqual(parse_human_size("8.30 MiB"), int(8.30 * 1024 * 1024))
        self.assertEqual(parse_human_size("537.3\xa0MB"), int(537.3 * 1000 * 1000))
        self.assertEqual(parse_human_size("2 GiB"), 2 * 1024**3)

        sample_pac = """
Name            : alacritty
Version         : 0.17.0-1
Description     : A cross-platform, GPU-accelerated terminal emulator
Required By     : None
Installed Size  : 8.30 MiB
Install Date    : Tue 07 Apr 2026 12:08:22 AM PDT

Name            : linux
Version         : 7.3.5.arch1-1
Description     : The Linux kernel
Required By     : None
Installed Size  : 140.00 MiB
Install Date    : Tue 07 Apr 2026 12:08:22 AM PDT

Name            : my-aur-tool
Version         : 1.0-1
Description     : Custom AUR app
Required By     : None
Installed Size  : 50.00 MiB
"""
        parsed = parse_pacman_qi_output(sample_pac, foreign_pkgs={"my-aur-tool"})
        by_id = {a.app_id: a for a in parsed}
        self.assertEqual(by_id["alacritty"].source, "pacman")
        self.assertFalse(by_id["alacritty"].protected)
        self.assertTrue(by_id["linux"].protected)
        self.assertEqual(by_id["my-aur-tool"].source, "aur")

        sample_fp = (
            "Application ID\tName\tInstalled size\tOrigin\n"
            "md.obsidian.Obsidian\tObsidian\t614.5\xa0MB\tflathub\n"
        )
        fp_apps = parse_flatpak_output(sample_fp)
        self.assertEqual(len(fp_apps), 1)
        self.assertEqual(fp_apps[0].app_id, "md.obsidian.Obsidian")
        self.assertEqual(fp_apps[0].name, "Obsidian")
        self.assertGreater(fp_apps[0].size_bytes, 600_000_000)

    def test_appimage_uninstall_leftovers_and_protected_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            apps_dir = fake_home / "Applications"
            apps_dir.mkdir(parents=True)
            img = apps_dir / "DemoApp.AppImage"
            img.write_bytes(b"A" * 4096)

            cfg_dir = fake_home / ".config" / "demoapp"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "prefs.json").write_text("{}", encoding="utf-8")

            desktop_dir = fake_home / ".local" / "share" / "applications"
            desktop_dir.mkdir(parents=True)
            desktop_file = desktop_dir / "demoapp.desktop"
            desktop_file.write_text(f"[Desktop Entry]\nExec={img}\n", encoding="utf-8")

            found = scan_appimages(directories=[apps_dir], home=fake_home)
            self.assertEqual(len(found), 1)
            leftovers = find_leftover_paths(found[0], home=fake_home)
            self.assertIn(cfg_dir, leftovers)
            self.assertIn(desktop_file, leftovers)

            protected_pkg = InstalledApp("pacman", "systemd", "systemd", protected=True, protected_reason="核心")
            outcome = uninstall_apps(
                [protected_pkg, found[0]],
                purge_data=True,
                dry_run=False,
                mode="delete",
                interactive=False,
                home=fake_home,
            )
            self.assertEqual(len(outcome.skipped), 1)
            self.assertEqual(outcome.skipped[0][0], "systemd")
            self.assertIn(str(img), outcome.succeeded)
            self.assertFalse(img.exists())
            self.assertFalse(cfg_dir.exists())
            self.assertFalse(desktop_file.exists())

    def test_tui_state_large_files_and_apps_tabs(self) -> None:
        cfg = AppConfig()
        junk = CleanCandidate("system_cache", "user_cache", Path("/home/u/.cache/x"), 100, 20.0, "r")
        big = CleanCandidate("large_files", "large_file", Path("/home/u/Videos/big.mkv"), 500_000_000, 1.0, "big")
        app_ok = InstalledApp("flatpak", "md.obsidian.Obsidian", "Obsidian", size_bytes=600_000_000)
        app_core = InstalledApp("pacman", "linux", "linux", size_bytes=140_000_000, protected=True, protected_reason="核心")

        state = TuiState(config=cfg, mode="trash", candidates=[junk, big], apps=[app_ok, app_core], apps_loaded=True)
        # Tab 0 ("all_junk") must NOT mix large_files in
        self.assertEqual([c.category for c in state.visible_candidates()], ["system_cache"])
        # Tab 5 ("large_files") shows only large_files
        state.active_tab = 5
        self.assertEqual([c.category for c in state.visible_candidates()], ["large_files"])
        # Tab 6 ("apps") blocks selecting protected core apps, allows normal apps
        state.active_tab = 6
        self.assertTrue(state.is_apps_tab)
        # Sorted by size descending: Obsidian (index 0), linux (index 1)
        state.cursor = 0
        state.toggle_current()
        self.assertEqual(state.selected_apps_stats(), (1, 600_000_000))
        state.cursor = 1
        state.toggle_current()  # Protected -> must remain unselected
        self.assertEqual(state.selected_apps_stats(), (1, 600_000_000))


if __name__ == "__main__":
    unittest.main()
