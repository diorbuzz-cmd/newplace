from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE_EXE = ROOT / "var" / "windows-dist" / "NaverPlaceNews.exe"
SOURCE_GUIDE = ROOT / "packaging" / "README-Windows.md"
RELEASE_ROOT = ROOT / "var" / "windows-release"
BUNDLE_NAME = "NaverPlaceNews-Windows-Preview"
EXPECTED_PYINSTALLER = "6.16.0"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _command_output(argv: list[str], *, default: str) -> str:
    try:
        completed = subprocess.run(
            argv,
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return default
    value = completed.stdout.strip()
    return value if completed.returncode == 0 and value else default


def _git_is_dirty() -> bool:
    try:
        completed = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return True
    return completed.returncode != 0 or bool(completed.stdout.strip())


def source_tree_sha256() -> str:
    candidates: list[Path] = []
    for directory in (ROOT / "src", ROOT / "packaging", ROOT / "scripts"):
        candidates.extend(path for path in directory.rglob("*") if path.is_file())
    candidates.extend((ROOT / "pyproject.toml", ROOT / "uv.lock"))
    digest = hashlib.sha256()
    for path in sorted(set(candidates), key=lambda item: item.relative_to(ROOT).as_posix()):
        relative = path.relative_to(ROOT).as_posix().encode("utf-8")
        content = path.read_bytes()
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


def build_metadata(*, source_date_epoch: int | None = None) -> dict[str, object]:
    pyinstaller_version = importlib.metadata.version("pyinstaller")
    if pyinstaller_version != EXPECTED_PYINSTALLER:
        raise RuntimeError(f"PyInstaller {EXPECTED_PYINSTALLER} is required")
    revision = _command_output(["git", "rev-parse", "HEAD"], default="UNKNOWN")
    if source_date_epoch is None:
        raw_epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
        if not raw_epoch:
            raw_epoch = _command_output(["git", "show", "-s", "--format=%ct", "HEAD"], default="0")
        source_date_epoch = int(raw_epoch)
    return {
        "source_revision": revision,
        "source_dirty": _git_is_dirty(),
        "source_tree_sha256": source_tree_sha256(),
        "python_version": platform.python_version(),
        "pyinstaller_version": pyinstaller_version,
        "source_date_epoch": source_date_epoch,
        "build_command": "uv run --group build python scripts/build_windows_standalone.py",
    }


def _write_fixed_zip_member(target: zipfile.ZipFile, path: Path, arcname: str) -> None:
    info = zipfile.ZipInfo(arcname, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    target.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def build_release(
    *,
    source_exe: Path,
    source_guide: Path,
    release_root: Path,
    metadata: dict[str, object],
) -> dict[str, object]:
    for required in (source_exe, source_guide):
        if not required.is_file():
            raise FileNotFoundError(required)
    required_metadata = {
        "source_revision",
        "source_dirty",
        "source_tree_sha256",
        "python_version",
        "pyinstaller_version",
        "source_date_epoch",
        "build_command",
    }
    if set(metadata) != required_metadata or type(metadata["source_date_epoch"]) is not int:
        raise ValueError("release metadata is invalid")

    bundle = release_root / BUNDLE_NAME
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir(parents=True)
    executable = bundle / "NaverPlaceNews.exe"
    guide = bundle / "README-Windows.md"
    shutil.copyfile(source_exe, executable)
    shutil.copyfile(source_guide, guide)

    executable_sha = sha256_file(executable)
    built_at = datetime.fromtimestamp(metadata["source_date_epoch"], timezone.utc).isoformat()
    manifest = {
        "artifact": executable.name,
        "artifact_type": "WINDOWS_STANDALONE_PREVIEW",
        "built_at_utc": built_at,
        "bytes": executable.stat().st_size,
        "sha256": executable_sha,
        "scope": "PREVIEW_ONLY",
        "external_submit_enabled": False,
        "provider_selection": "MANUAL_NO_AUTO_FALLBACK",
        "provider_credentials_bundled": False,
        "code_signed": False,
        **metadata,
    }
    (bundle / "release-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (bundle / "SHA256SUMS.txt").write_bytes(f"{executable_sha} *{executable.name}\n".encode("ascii"))

    archive = release_root / f"{BUNDLE_NAME}.zip"
    if archive.exists():
        archive.unlink()
    with zipfile.ZipFile(archive, "w") as target:
        for path in sorted(bundle.iterdir(), key=lambda item: item.name.casefold()):
            _write_fixed_zip_member(target, path, f"{BUNDLE_NAME}/{path.name}")
    archive_sha = sha256_file(archive)
    checksum = release_root / f"{BUNDLE_NAME}.zip.sha256"
    checksum.write_bytes(f"{archive_sha} *{archive.name}\n".encode("ascii"))
    return {
        "bundle": str(bundle.resolve()),
        "archive": str(archive.resolve()),
        "exe_sha256": executable_sha,
        "archive_sha256": archive_sha,
        "archive_bytes": archive.stat().st_size,
    }


def main() -> None:
    result = build_release(
        source_exe=SOURCE_EXE,
        source_guide=SOURCE_GUIDE,
        release_root=RELEASE_ROOT,
        metadata=build_metadata(),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
