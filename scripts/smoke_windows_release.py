from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RELEASE_ROOT = ROOT / "var" / "windows-release"
BUNDLE_NAME = "NaverPlaceNews-Windows-Preview"
RELEASE_ZIP = RELEASE_ROOT / f"{BUNDLE_NAME}.zip"
RELEASE_ZIP_CHECKSUM = RELEASE_ROOT / f"{BUNDLE_NAME}.zip.sha256"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_and_extract_release(destination: Path) -> tuple[Path, dict[str, object], str]:
    expected_zip_sha = RELEASE_ZIP_CHECKSUM.read_text(encoding="ascii").split()[0]
    actual_zip_sha = sha256_file(RELEASE_ZIP)
    if actual_zip_sha != expected_zip_sha:
        raise RuntimeError("release ZIP checksum mismatch")
    expected_members = {
        f"{BUNDLE_NAME}/NaverPlaceNews.exe",
        f"{BUNDLE_NAME}/README-Windows.md",
        f"{BUNDLE_NAME}/release-manifest.json",
        f"{BUNDLE_NAME}/SHA256SUMS.txt",
    }
    with zipfile.ZipFile(RELEASE_ZIP) as archive:
        if set(archive.namelist()) != expected_members:
            raise RuntimeError("release ZIP members are invalid")
        archive.extractall(destination)
    bundle = destination / BUNDLE_NAME
    executable = bundle / "NaverPlaceNews.exe"
    manifest = json.loads((bundle / "release-manifest.json").read_text(encoding="utf-8"))
    internal_sha = (bundle / "SHA256SUMS.txt").read_text(encoding="ascii").split()[0]
    actual_exe_sha = sha256_file(executable)
    if manifest.get("sha256") != actual_exe_sha or internal_sha != actual_exe_sha:
        raise RuntimeError("release EXE checksum mismatch")
    if manifest.get("bytes") != executable.stat().st_size:
        raise RuntimeError("release EXE size mismatch")
    return executable, manifest, actual_zip_sha


def base_environment(root: Path) -> dict[str, str]:
    system_root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    environment = {
        "SYSTEMROOT": str(system_root),
        "WINDIR": str(system_root),
        "COMSPEC": str(system_root / "System32" / "cmd.exe"),
        "PATH": str(system_root / "System32"),
        "TEMP": str(root / "temp"),
        "TMP": str(root / "temp"),
        "USERPROFILE": str(root / "user"),
        "APPDATA": str(root / "user" / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(root / "localappdata"),
    }
    for key in ("TEMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        Path(environment[key]).mkdir(parents=True, exist_ok=True)
    return environment


def run_check(executable: Path, root: Path, environment: dict[str, str]) -> dict[str, object]:
    report = root / "check-report.json"
    completed = subprocess.run(
        [str(executable), "--check", "--report", str(report)],
        cwd=root,
        env=environment,
        check=False,
        timeout=90,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"check mode exited {completed.returncode}")
    return json.loads(report.read_text(encoding="utf-8"))


def free_port() -> int:
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        return int(candidate.getsockname()[1])


def request_json(url: str) -> dict[str, object]:
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.load(response)


def run_server_smoke(executable: Path, root: Path, environment: dict[str, str]) -> dict[str, object]:
    port = free_port()
    process = subprocess.Popen(
        [str(executable), "--no-browser", "--port", str(port)],
        cwd=root,
        env=environment,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        last_error: Exception | None = None
        for _ in range(160):
            if process.poll() is not None:
                raise RuntimeError(f"server exited {process.returncode}")
            try:
                health = request_json(base + "/health")
                break
            except Exception as exc:
                last_error = exc
                time.sleep(0.25)
        else:
            raise RuntimeError(f"server did not become ready: {last_error}")
        contract = request_json(base + "/api/contract")
        providers = request_json(base + "/api/ai/providers")
        with urllib.request.urlopen(base + "/", timeout=5) as response:
            root_html = response.read().decode("utf-8")
        app_root = Path(environment["LOCALAPPDATA"]) / "NaverPlaceNews"
        database = app_root / "data" / "local-ui.sqlite3"
        log_file = app_root / "logs" / "app.log"
        return {
            "health_status": health.get("status"),
            "external_submit_enabled": health.get("external_submit_enabled"),
            "credential_capture": (
                contract.get("subscription_ai", {}).get("credential_capture")
                if type(contract.get("subscription_ai")) is dict
                else None
            ),
            "provider_statuses": {
                item["provider"]: item["status"] for item in providers.get("providers", [])
            },
            "onboarding_present": all(
                marker in root_html
                for marker in (
                    'id="ai-setup-panel"',
                    'id="setup-codex-status"',
                    'id="setup-claude-status"',
                )
            ),
            "database_created": database.is_file(),
            "database_under_localappdata": str(database).startswith(environment["LOCALAPPDATA"]),
            "log_created": log_file.is_file(),
        }
    finally:
        subprocess.run(
            ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main() -> None:
    if not RELEASE_ZIP.is_file() or not RELEASE_ZIP_CHECKSUM.is_file():
        raise FileNotFoundError(RELEASE_ZIP)
    with tempfile.TemporaryDirectory(prefix="windows-release-smoke-", dir=ROOT / "var") as raw_root:
        smoke_root = Path(raw_root)
        executable, manifest, zip_sha = verify_and_extract_release(smoke_root / "extracted")

        clean_root = smoke_root / "clean-pc"
        clean_root.mkdir()
        clean_environment = base_environment(clean_root)
        clean_check = run_check(executable, clean_root, clean_environment)
        clean_server = run_server_smoke(executable, clean_root, clean_environment)

        subscription_root = smoke_root / "subscription-pc"
        subscription_root.mkdir()
        subscription_environment = base_environment(subscription_root)
        system_root = Path(subscription_environment["SYSTEMROOT"])
        real_appdata = Path(os.environ["APPDATA"])
        subscription_environment["APPDATA"] = str(real_appdata)
        subscription_environment["USERPROFILE"] = os.environ["USERPROFILE"]
        subscription_environment["PATH"] = os.pathsep.join(
            (
                str(system_root / "System32"),
                str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs"),
                str(real_appdata / "npm"),
            )
        )
        subscription_check = run_check(executable, subscription_root, subscription_environment)

        clean_statuses = {item["provider"]: item["status"] for item in clean_check["providers"]}
        subscription_statuses = {item["provider"]: item["status"] for item in subscription_check["providers"]}
        if clean_statuses != {"codex": "UNAVAILABLE", "claude": "UNAVAILABLE"}:
            raise RuntimeError(f"clean provider status mismatch: {clean_statuses}")
        if subscription_statuses["codex"] != "READY":
            raise RuntimeError(f"subscription provider status mismatch: {subscription_statuses}")
        expected_clean_server = {
            "health_status": "ok",
            "external_submit_enabled": False,
            "credential_capture": False,
            "provider_statuses": {"codex": "UNAVAILABLE", "claude": "UNAVAILABLE"},
            "onboarding_present": True,
            "database_created": True,
            "database_under_localappdata": True,
            "log_created": True,
        }
        if clean_server != expected_clean_server:
            raise RuntimeError(f"clean server smoke mismatch: {clean_server}")

        print(
            json.dumps(
                {
                    "release_zip_sha256": zip_sha,
                    "release_manifest": manifest,
                    "clean_pc_check": clean_check,
                    "clean_pc_server": clean_server,
                    "subscription_pc_check": subscription_check,
                    "child_path_excludes": ["python", "git-bash", "project-src"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
