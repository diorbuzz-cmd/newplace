from __future__ import annotations

import importlib.metadata
import platform
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_PYTHON = "3.11.15"
EXPECTED_PYINSTALLER = "6.16.0"


def main() -> int:
    if sys.platform != "win32":
        raise RuntimeError("Windows build host is required")
    if platform.python_version() != EXPECTED_PYTHON:
        raise RuntimeError(f"Python {EXPECTED_PYTHON} is required")
    if importlib.metadata.version("pyinstaller") != EXPECTED_PYINSTALLER:
        raise RuntimeError(f"PyInstaller {EXPECTED_PYINSTALLER} is required")

    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(ROOT / "var" / "windows-dist"),
            "--workpath",
            str(ROOT / "var" / "windows-build"),
            str(ROOT / "packaging" / "NaverPlaceNews.spec"),
        ],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_windows_release.py")],
        cwd=ROOT,
        check=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
