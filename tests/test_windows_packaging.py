from pathlib import Path
import importlib.util
import json
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
_RELEASE_SPEC = importlib.util.spec_from_file_location(
    "build_windows_release_for_test",
    ROOT / "scripts" / "build_windows_release.py",
)
if _RELEASE_SPEC is None or _RELEASE_SPEC.loader is None:
    raise RuntimeError("release helper cannot be loaded")
_RELEASE_MODULE = importlib.util.module_from_spec(_RELEASE_SPEC)
_RELEASE_SPEC.loader.exec_module(_RELEASE_MODULE)
BUNDLE_NAME = _RELEASE_MODULE.BUNDLE_NAME
build_release = _RELEASE_MODULE.build_release
sha256_file = _RELEASE_MODULE.sha256_file


class WindowsPackagingTests(unittest.TestCase):
    def test_build_toolchain_is_pinned_and_release_smoke_targets_zip(self):
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        build_script = (ROOT / "scripts" / "build_windows_standalone.py").read_text(encoding="utf-8")
        smoke_script = (ROOT / "scripts" / "smoke_windows_release.py").read_text(encoding="utf-8")

        self.assertIn('pyinstaller==6.16.0', project)
        self.assertIn('EXPECTED_PYTHON = "3.11.15"', build_script)
        self.assertIn('EXPECTED_PYINSTALLER = "6.16.0"', build_script)
        self.assertIn('RELEASE_ZIP = RELEASE_ROOT', smoke_script)
        self.assertIn('verify_and_extract_release', smoke_script)
        self.assertNotIn('windows-dist/NaverPlaceNews.exe', smoke_script)

    def test_release_helper_is_deterministic_and_records_toolchain_identity(self):
        with tempfile.TemporaryDirectory(dir=".") as raw_dir:
            root = Path(raw_dir)
            source_exe = root / "source.exe"
            source_guide = root / "guide.md"
            release_root = root / "release"
            source_exe.write_bytes(b"synthetic-windows-executable")
            source_guide.write_text("safe representative guide", encoding="utf-8")
            metadata = {
                "source_revision": "a" * 40,
                "source_dirty": False,
                "source_tree_sha256": "b" * 64,
                "python_version": "3.11.15",
                "pyinstaller_version": "6.16.0",
                "source_date_epoch": 1_700_000_000,
                "build_command": "uv run --group build python scripts/build_windows_standalone.py",
            }

            first = build_release(
                source_exe=source_exe,
                source_guide=source_guide,
                release_root=release_root,
                metadata=metadata,
            )
            first_archive = Path(first["archive"])
            first_bytes = first_archive.read_bytes()
            second = build_release(
                source_exe=source_exe,
                source_guide=source_guide,
                release_root=release_root,
                metadata=metadata,
            )

            self.assertEqual(first["archive_sha256"], second["archive_sha256"])
            self.assertEqual(first_bytes, Path(second["archive"]).read_bytes())
            manifest_path = release_root / BUNDLE_NAME / "release-manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["source_revision"], "a" * 40)
            self.assertEqual(manifest["source_tree_sha256"], "b" * 64)
            self.assertEqual(manifest["python_version"], "3.11.15")
            self.assertEqual(manifest["pyinstaller_version"], "6.16.0")
            self.assertEqual(manifest["sha256"], sha256_file(release_root / BUNDLE_NAME / "NaverPlaceNews.exe"))
            with zipfile.ZipFile(first_archive) as archive:
                self.assertEqual(
                    archive.namelist(),
                    [
                        f"{BUNDLE_NAME}/NaverPlaceNews.exe",
                        f"{BUNDLE_NAME}/README-Windows.md",
                        f"{BUNDLE_NAME}/release-manifest.json",
                        f"{BUNDLE_NAME}/SHA256SUMS.txt",
                    ],
                )

    def test_spec_builds_windowed_onefile_and_bundles_reviewed_registry(self):
        spec = (ROOT / "packaging" / "NaverPlaceNews.spec").read_text(encoding="utf-8")

        self.assertIn('PROJECT_ROOT / "packaging" / "windows_entry.py"', spec)
        self.assertIn('PROJECT_ROOT / "src"', spec)
        self.assertIn('collect_data_files("naver_place_news"', spec)
        self.assertIn('includes=["resources/*.json"]', spec)
        self.assertIn('name="NaverPlaceNews"', spec)
        self.assertIn("console=False", spec)
        self.assertIn("upx=False", spec)

    def test_entry_delegates_only_to_windows_launcher(self):
        entry = (ROOT / "packaging" / "windows_entry.py").read_text(encoding="utf-8")

        self.assertIn("from naver_place_news.windows_app import main", entry)
        self.assertIn("raise SystemExit(main())", entry)
        self.assertNotIn("webbrowser", entry)
        self.assertNotIn("subprocess", entry)

    def test_representative_guide_explains_local_subscription_and_unsigned_build(self):
        guide = (ROOT / "packaging" / "README-Windows.md").read_text(encoding="utf-8")

        for marker in (
            "각 대표님의 컴퓨터",
            "Codex 또는 Claude",
            "로그인 정보는 저장하지 않습니다",
            "%LOCALAPPDATA%\\NaverPlaceNews",
            "서명되지 않은 1차 시험판",
            "PREVIEW_ONLY",
            "공식 CLI",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, guide)


if __name__ == "__main__":
    unittest.main()
