from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import threading
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from .subscription_ai import ClaudeCliProvider, CodexCliProvider, SubscriptionAiService
from .web_ui import HOST, create_server


@dataclass(frozen=True, slots=True)
class RuntimePaths:
    root: Path
    database: Path
    ai_scratch: Path
    log_file: Path


def build_runtime_paths(environ: Mapping[str, str] | None = None) -> RuntimePaths:
    values = os.environ if environ is None else environ
    local_app_data = values.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        base = Path(local_app_data).expanduser().resolve()
    else:
        base = (Path.home() / "AppData" / "Local").resolve()
    root = base / "NaverPlaceNews"
    return RuntimePaths(
        root=root,
        database=root / "data" / "local-ui.sqlite3",
        ai_scratch=root / "runtime" / "ai",
        log_file=root / "logs" / "app.log",
    )


def _ensure_runtime_directories(paths: RuntimePaths) -> None:
    paths.database.parent.mkdir(parents=True, exist_ok=True)
    paths.ai_scratch.mkdir(parents=True, exist_ok=True)
    paths.log_file.parent.mkdir(parents=True, exist_ok=True)


def _append_event(paths: RuntimePaths, code: str) -> None:
    allowed = {"CHECK_OK", "SERVER_READY", "APP_STOPPED", "STARTUP_FAILED"}
    if code not in allowed:
        raise ValueError("unsupported application event")
    timestamp = datetime.now(timezone.utc).isoformat()
    with paths.log_file.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(f"{timestamp} {code}\n")


def _default_provider_status_reader(paths: RuntimePaths) -> Callable[[], dict[str, object]]:
    service = SubscriptionAiService(
        {
            "codex": CodexCliProvider(scratch_root=paths.ai_scratch),
            "claude": ClaudeCliProvider(scratch_root=paths.ai_scratch),
        }
    )

    def read() -> dict[str, object]:
        return {
            "scope": "PREVIEW_ONLY",
            "selection_mode": "MANUAL_NO_AUTO_FALLBACK",
            "providers": service.provider_statuses(),
        }

    return read


def build_check_report(paths: RuntimePaths, provider_payload: object) -> dict[str, object]:
    if type(provider_payload) is not dict or type(provider_payload.get("providers")) is not list:
        raise ValueError("provider status payload is invalid")
    providers: list[dict[str, str]] = []
    for item in provider_payload["providers"]:
        if type(item) is not dict:
            raise ValueError("provider status is invalid")
        provider = item.get("provider")
        label = item.get("label")
        status = item.get("status")
        if provider not in {"codex", "claude"} or type(label) is not str or status not in {
            "READY",
            "LOGIN_REQUIRED",
            "UNAVAILABLE",
        }:
            raise ValueError("provider status is invalid")
        providers.append({"provider": provider, "label": label, "status": status})
    return {
        "status": "ok",
        "app": "NaverPlaceNews",
        "scope": "PREVIEW_ONLY",
        "selection_mode": "MANUAL_NO_AUTO_FALLBACK",
        "data_root_ready": paths.root.is_absolute(),
        "providers": providers,
    }


def _write_report(path: Path, payload: dict[str, object]) -> None:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)


def run(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    provider_status_reader: Callable[[], dict[str, object]] | None = None,
    server_factory: Callable[..., object] = create_server,
    browser_open: Callable[[str], object] = webbrowser.open,
    browser_delay_seconds: float = 0.4,
) -> int:
    parser = argparse.ArgumentParser(description="Windows용 네이버 새소식 로컬 앱")
    parser.add_argument("--check", action="store_true", help="서버를 열지 않고 실행 준비 상태만 검사합니다.")
    parser.add_argument("--report", type=Path, help="--check JSON 보고서 저장 경로")
    parser.add_argument("--port", type=int, default=0, help="0이면 Windows가 사용 가능한 포트를 선택합니다.")
    parser.add_argument("--no-browser", action="store_true", help="기본 브라우저를 자동으로 열지 않습니다.")
    args = parser.parse_args(argv)
    if args.port < 0 or args.port > 65535:
        parser.error("--port must be between 0 and 65535")
    if args.report is not None and not args.check:
        parser.error("--report requires --check")

    paths = build_runtime_paths(environ)
    _ensure_runtime_directories(paths)
    read_status = provider_status_reader or _default_provider_status_reader(paths)

    if args.check:
        report = build_check_report(paths, read_status())
        if args.report is not None:
            _write_report(args.report, report)
        _append_event(paths, "CHECK_OK")
        return 0

    server = server_factory(paths.database, args.port, app_data_dir=paths.root)
    _append_event(paths, "SERVER_READY")
    port = int(server.server_address[1])
    url = f"http://{HOST}:{port}"
    timer: threading.Timer | None = None
    if not args.no_browser:
        if browser_delay_seconds <= 0:
            browser_open(url)
        else:
            timer = threading.Timer(browser_delay_seconds, browser_open, args=(url,))
            timer.daemon = True
            timer.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        _append_event(paths, "APP_STOPPED")
        if timer is not None:
            timer.cancel()
    return 0


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    try:
        return run(argv)
    except Exception:
        try:
            paths = build_runtime_paths()
            _ensure_runtime_directories(paths)
            _append_event(paths, "STARTUP_FAILED")
        except (OSError, ValueError):
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
