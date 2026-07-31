from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from naver_place_news.windows_app import (
    build_check_report,
    build_runtime_paths,
    run,
)


class FakeProviderStatusReader:
    def __call__(self):
        return {
            "scope": "PREVIEW_ONLY",
            "selection_mode": "MANUAL_NO_AUTO_FALLBACK",
            "providers": [
                {"provider": "codex", "label": "Codex", "status": "READY"},
                {"provider": "claude", "label": "Claude", "status": "LOGIN_REQUIRED"},
            ],
        }


class FakeServer:
    def __init__(self):
        self.server_address = ("127.0.0.1", 9123)
        self.served = False
        self.closed = False

    def serve_forever(self):
        self.served = True

    def server_close(self):
        self.closed = True


class WindowsAppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=".")
        self.root = Path(self.temp.name).resolve()

    def tearDown(self):
        self.temp.cleanup()

    def test_runtime_paths_use_localappdata_and_never_project_var(self):
        paths = build_runtime_paths({"LOCALAPPDATA": str(self.root)})

        self.assertEqual(paths.root, self.root / "NaverPlaceNews")
        self.assertEqual(paths.database, paths.root / "data" / "local-ui.sqlite3")
        self.assertEqual(paths.ai_scratch, paths.root / "runtime" / "ai")
        self.assertEqual(paths.log_file, paths.root / "logs" / "app.log")
        self.assertTrue(paths.database.is_absolute())
        self.assertNotIn(Path.cwd() / "var", paths.database.parents)

    def test_check_report_contains_only_safe_provider_and_runtime_fields(self):
        paths = build_runtime_paths({"LOCALAPPDATA": str(self.root)})
        report = build_check_report(paths, FakeProviderStatusReader()())

        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["scope"], "PREVIEW_ONLY")
        self.assertEqual(report["selection_mode"], "MANUAL_NO_AUTO_FALLBACK")
        self.assertEqual(report["providers"][0]["status"], "READY")
        self.assertNotIn("token", json.dumps(report).casefold())
        self.assertNotIn("authorization", json.dumps(report).casefold())
        self.assertNotIn("stdout", json.dumps(report).casefold())
        self.assertNotIn("stderr", json.dumps(report).casefold())

    def test_check_mode_writes_report_without_starting_server_or_browser(self):
        report_path = self.root / "check.json"
        calls = []

        exit_code = run(
            ["--check", "--report", str(report_path)],
            environ={"LOCALAPPDATA": str(self.root)},
            provider_status_reader=FakeProviderStatusReader(),
            server_factory=lambda *args, **kwargs: calls.append("server"),
            browser_open=lambda url: calls.append(url),
        )

        self.assertEqual(exit_code, 0)
        self.assertEqual(calls, [])
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["providers"][1]["status"], "LOGIN_REQUIRED")
        self.assertTrue((self.root / "NaverPlaceNews" / "data").is_dir())
        self.assertTrue((self.root / "NaverPlaceNews" / "runtime" / "ai").is_dir())
        log_text = (self.root / "NaverPlaceNews" / "logs" / "app.log").read_text(encoding="utf-8")
        self.assertRegex(log_text, r"^\d{4}-\d{2}-\d{2}T[^ ]+ CHECK_OK\n$")
        self.assertNotIn(str(self.root), log_text)
        self.assertNotIn("LOGIN_REQUIRED", log_text)

    def test_normal_mode_passes_local_paths_and_opens_actual_loopback_url(self):
        fake_server = FakeServer()
        factory_calls = []
        opened = []

        def server_factory(database, port, *, app_data_dir):
            factory_calls.append((database, port, app_data_dir))
            return fake_server

        exit_code = run(
            ["--port", "9123"],
            environ={"LOCALAPPDATA": str(self.root)},
            provider_status_reader=FakeProviderStatusReader(),
            server_factory=server_factory,
            browser_open=opened.append,
            browser_delay_seconds=0,
        )

        paths = build_runtime_paths({"LOCALAPPDATA": str(self.root)})
        self.assertEqual(exit_code, 0)
        self.assertEqual(factory_calls, [(paths.database, 9123, paths.root)])
        self.assertEqual(opened, ["http://127.0.0.1:9123"])
        self.assertTrue(fake_server.served)
        self.assertTrue(fake_server.closed)


if __name__ == "__main__":
    unittest.main()
