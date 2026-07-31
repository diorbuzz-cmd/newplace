from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from naver_place_news.subscription_ai import (
    AiOutputRejected,
    ClaudeCliProvider,
    CodexCliProvider,
    CommandResult,
    ProviderExecutionError,
    ProviderLoginRequired,
    ProviderResult,
    ProviderUnavailable,
    SubscriptionAiService,
    _default_runner,
    discover_cli_executable,
)


class RecordingRunner:
    def __init__(
        self,
        results: list[CommandResult],
        *,
        codex_output: dict[str, object] | None = None,
        codex_version: str = "codex-cli 0.144.6",
    ):
        self.results = list(results)
        self.codex_output = codex_output
        self.codex_version = codex_version
        self.calls: list[dict[str, object]] = []

    def __call__(
        self,
        argv: tuple[str, ...],
        *,
        input_text: str,
        timeout_seconds: int,
        cwd: Path,
    ) -> CommandResult:
        self.calls.append(
            {
                "argv": argv,
                "input_text": input_text,
                "timeout_seconds": timeout_seconds,
                "cwd": cwd,
            }
        )
        if argv[-1:] == ("--version",):
            return CommandResult(0, self.codex_version, "")
        if self.codex_output is not None and "--output-last-message" in argv:
            output_index = argv.index("--output-last-message") + 1
            Path(argv[output_index]).write_text(
                json.dumps(self.codex_output, ensure_ascii=False),
                encoding="utf-8",
            )
        if not self.results:
            raise AssertionError("unexpected command invocation")
        return self.results.pop(0)


class SubscriptionAiProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=".")
        self.scratch_root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_codex_status_and_structured_generation_use_stdin_without_shell(self):
        runner = RecordingRunner(
            [
                CommandResult(0, "Logged in using ChatGPT\n", ""),
                CommandResult(0, "", ""),
            ],
            codex_output={"status": "READY", "questions": [], "angles": []},
        )
        provider = CodexCliProvider(
            executable="C:/tools/codex.exe",
            scratch_root=self.scratch_root,
            runner=runner,
        )

        status = provider.status()
        result = provider.generate(
            role="CONTENT_PLANNER",
            prompt="검증된 입력만 사용하세요.\n두 번째 줄도 전달되어야 합니다.",
            schema={"type": "object"},
        )

        self.assertEqual(status["provider"], "codex")
        self.assertEqual(status["status"], "READY")
        self.assertEqual(result.provider, "codex")
        self.assertEqual(result.output["status"], "READY")
        generate_call = next(call for call in runner.calls if "exec" in call["argv"])
        argv = generate_call["argv"]
        self.assertIsInstance(argv, tuple)
        self.assertEqual(argv[0], "C:/tools/codex.exe")
        self.assertEqual(argv[-1], "-")
        self.assertIn("--skip-git-repo-check", argv)
        self.assertIn("--ephemeral", argv)
        self.assertIn("--ignore-user-config", argv)
        self.assertIn("--ignore-rules", argv)
        self.assertIn("--output-schema", argv)
        self.assertIn("--output-last-message", argv)
        self.assertTrue(Path(generate_call["cwd"]).is_absolute())
        self.assertTrue(Path(argv[argv.index("--output-schema") + 1]).is_absolute())
        self.assertTrue(Path(argv[argv.index("--output-last-message") + 1]).is_absolute())
        self.assertEqual(generate_call["input_text"], "검증된 입력만 사용하세요.\n두 번째 줄도 전달되어야 합니다.")
        self.assertTrue(str(generate_call["cwd"]).startswith(str(self.scratch_root.resolve())))
        self.assertFalse(Path(generate_call["cwd"]).joinpath("src").exists())

    def test_claude_status_reports_login_required_and_does_not_generate(self):
        runner = RecordingRunner([CommandResult(1, "Not logged in. Run claude auth login to authenticate.\n", "")])
        provider = ClaudeCliProvider(
            executable="C:/tools/claude.exe",
            scratch_root=self.scratch_root,
            runner=runner,
        )

        status = provider.status()

        self.assertEqual(status["provider"], "claude")
        self.assertEqual(status["status"], "LOGIN_REQUIRED")
        self.assertEqual(len(runner.calls), 1)
        self.assertNotIn("Not logged in", json.dumps(status, ensure_ascii=False))

    def test_claude_status_reports_login_required_for_current_logged_out_json(self):
        runner = RecordingRunner(
            [CommandResult(1, '{"loggedIn": false, "authMethod": "none", "apiProvider": "firstParty"}', "")]
        )
        provider = ClaudeCliProvider(
            executable="C:/tools/claude.exe",
            scratch_root=self.scratch_root,
            runner=runner,
        )

        status = provider.status()

        self.assertEqual(status, {"provider": "claude", "label": "Claude", "status": "LOGIN_REQUIRED"})

    def test_ambiguous_success_output_never_becomes_ready(self):
        cases = (
            (CodexCliProvider, CommandResult(0, "Not logged in", ""), "codex"),
            (CodexCliProvider, CommandResult(0, "", ""), "codex"),
            (ClaudeCliProvider, CommandResult(0, "", ""), "claude"),
            (ClaudeCliProvider, CommandResult(0, "unexpected status output", ""), "claude"),
        )
        for provider_class, command_result, provider_id in cases:
            with self.subTest(provider=provider_id, output=command_result.stdout):
                provider = provider_class(
                    executable=f"C:/tools/{provider_id}.exe",
                    scratch_root=self.scratch_root,
                    runner=RecordingRunner([command_result]),
                )

                self.assertNotEqual(provider.status()["status"], "READY")

    def test_api_key_authentication_is_not_subscription_ready(self):
        codex = CodexCliProvider(
            executable="C:/tools/codex.exe",
            scratch_root=self.scratch_root,
            runner=RecordingRunner([CommandResult(0, "Logged in using an API key", "")]),
        )
        claude = ClaudeCliProvider(
            executable="C:/tools/claude.exe",
            scratch_root=self.scratch_root,
            runner=RecordingRunner(
                [CommandResult(0, '{"loggedIn":true,"authMethod":"api_key","apiProvider":"firstParty"}', "")]
            ),
        )

        self.assertNotEqual(codex.status()["status"], "READY")
        self.assertNotEqual(claude.status()["status"], "READY")

    def test_claude_oauth_status_is_subscription_ready(self):
        provider = ClaudeCliProvider(
            executable="C:/tools/claude.exe",
            scratch_root=self.scratch_root,
            runner=RecordingRunner(
                [CommandResult(0, '{"loggedIn":true,"authMethod":"oauth","apiProvider":"firstParty"}', "")]
            ),
        )

        self.assertEqual(provider.status()["status"], "READY")

    def test_codex_generation_pins_version_and_disables_all_known_tool_features(self):
        runner = RecordingRunner(
            [CommandResult(0, "codex-cli 0.144.6", ""), CommandResult(0, "", "")],
            codex_output={"status": "READY"},
        )
        provider = CodexCliProvider(
            executable="C:/tools/codex.exe",
            scratch_root=self.scratch_root,
            runner=runner,
        )

        provider.generate(role="WRITER", prompt="bounded", schema={"type": "object"})

        self.assertEqual(runner.calls[0]["argv"], ("C:/tools/codex.exe", "--version"))
        argv = runner.calls[1]["argv"]
        self.assertIn("--strict-config", argv)
        disabled = {argv[index + 1] for index, value in enumerate(argv[:-1]) if value == "--disable"}
        self.assertTrue(
            {
                "shell_tool",
                "browser_use",
                "browser_use_external",
                "browser_use_full_cdp_access",
                "computer_use",
                "apps",
                "code_mode",
                "code_mode_host",
                "image_generation",
                "multi_agent",
                "multi_agent_v2",
                "hooks",
                "in_app_browser",
                "remote_plugin",
                "tool_call_mcp_elicitation",
                "workspace_dependencies",
            }.issubset(disabled)
        )

    def test_subprocess_runner_removes_secret_and_api_billing_environment(self):
        completed = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.dict(
            os.environ,
            {
                "PATH": "C:/Windows/System32",
                "USERPROFILE": "C:/Users/tester",
                "OPENAI_API_KEY": "secret-openai",
                "ANTHROPIC_API_KEY": "secret-anthropic",
                "OTHER_SERVICE_TOKEN": "secret-other",
                "SAFE_DISPLAY": "safe-value",
            },
            clear=True,
        ), mock.patch("naver_place_news.subscription_ai.subprocess.run", return_value=completed) as run:
            _default_runner(
                ("C:/tools/provider.exe", "status"),
                input_text="",
                timeout_seconds=1,
                cwd=self.scratch_root,
            )

        child_env = run.call_args.kwargs["env"]
        self.assertEqual(child_env["PATH"], "C:/Windows/System32")
        self.assertEqual(child_env["SAFE_DISPLAY"], "safe-value")
        self.assertNotIn("OPENAI_API_KEY", child_env)
        self.assertNotIn("ANTHROPIC_API_KEY", child_env)
        self.assertNotIn("OTHER_SERVICE_TOKEN", child_env)

    def test_auto_discovered_provider_is_rediscovered_after_install(self):
        runner = RecordingRunner([CommandResult(0, "Logged in using ChatGPT", "")])
        with mock.patch(
            "naver_place_news.subscription_ai.discover_cli_executable",
            side_effect=[None, "C:/tools/codex.exe"],
        ) as discover:
            provider = CodexCliProvider(scratch_root=self.scratch_root, runner=runner)

            status = provider.status()

        self.assertEqual(status["status"], "READY")
        self.assertEqual(discover.call_count, 2)

    def test_missing_executable_is_unavailable_without_invoking_runner(self):
        runner = RecordingRunner([])
        provider = CodexCliProvider(executable=None, scratch_root=self.scratch_root, runner=runner)

        status = provider.status()

        self.assertEqual(status["status"], "UNAVAILABLE")
        self.assertEqual(runner.calls, [])

    def test_windows_npm_cmd_wrapper_uses_extensionless_script_without_shell_string(self):
        with tempfile.TemporaryDirectory(dir=".") as raw_dir:
            root = Path(raw_dir)
            cmd = root / "codex.CMD"
            wrapper = root / "codex"
            cmd.write_text("@rem npm wrapper", encoding="utf-8")
            wrapper.write_text("#!/usr/bin/env bash", encoding="utf-8")
            runner = RecordingRunner([CommandResult(0, "", "Logged in using ChatGPT")])
            with mock.patch("naver_place_news.subscription_ai.shutil.which", return_value="C:/Git/bin/bash.exe"):
                provider = CodexCliProvider(
                    executable=str(cmd),
                    runner=runner,
                    scratch_root=root / "scratch",
                )

            self.assertEqual(provider.status()["status"], "READY")
            self.assertEqual(runner.calls[0]["argv"][:2], ("C:/Git/bin/bash.exe", str(wrapper)))

    def test_claude_structured_output_is_normalized_and_raw_transcript_is_not_returned(self):
        outer = {
            "type": "result",
            "subtype": "success",
            "result": "unused prose",
            "structured_output": {"status": "NEEDS_INPUT", "questions": [], "angles": []},
            "modelUsage": {"subscription-default": {}},
        }
        runner = RecordingRunner([CommandResult(0, json.dumps(outer), "")])
        provider = ClaudeCliProvider(
            executable="C:/tools/claude.exe",
            scratch_root=self.scratch_root,
            runner=runner,
        )

        result = provider.generate(
            role="CONTENT_PLANNER",
            prompt="bounded prompt",
            schema={"type": "object"},
        )

        self.assertEqual(result.provider, "claude")
        self.assertEqual(result.model, "subscription-default")
        self.assertEqual(result.output["status"], "NEEDS_INPUT")
        self.assertFalse(hasattr(result, "raw_stdout"))
        argv = runner.calls[0]["argv"]
        self.assertIn("--safe-mode", argv)
        self.assertIn("--disable-slash-commands", argv)
        self.assertIn("--no-chrome", argv)
        self.assertIn("--no-session-persistence", argv)
        self.assertIn("--json-schema", argv)
        self.assertNotIn("-", argv)
        self.assertEqual(runner.calls[0]["input_text"], "bounded prompt")

    def test_nonzero_generation_exit_is_sanitized(self):
        runner = RecordingRunner([CommandResult(7, "possibly sensitive output", "possibly sensitive error")])
        provider = ClaudeCliProvider(
            executable="C:/tools/claude.exe",
            scratch_root=self.scratch_root,
            runner=runner,
        )

        with self.assertRaisesRegex(ProviderExecutionError, "claude generation failed") as caught:
            provider.generate(role="WRITER", prompt="bounded", schema={"type": "object"})

        self.assertNotIn("sensitive", str(caught.exception))

    def test_discovery_uses_common_windows_npm_directory_when_path_is_missing(self):
        appdata = self.scratch_root / "AppData" / "Roaming"
        npm = appdata / "npm"
        npm.mkdir(parents=True)
        wrapper = npm / "codex.cmd"
        wrapper.write_text("trusted npm wrapper", encoding="utf-8")

        found = discover_cli_executable(
            "codex",
            environ={"APPDATA": str(appdata)},
            which=lambda command: None,
        )

        self.assertEqual(found, str(wrapper.resolve()))

    def test_windows_npm_wrappers_prefer_node_package_entry_without_git_bash(self):
        npm = self.scratch_root / "npm"
        node = self.scratch_root / "node.exe"
        node.write_bytes(b"")
        cases = (
            (CodexCliProvider, "codex", npm / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"),
            (
                ClaudeCliProvider,
                "claude",
                npm / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js",
            ),
        )
        for provider_class, command, entry in cases:
            with self.subTest(command=command):
                wrapper = npm / f"{command}.cmd"
                wrapper.parent.mkdir(parents=True, exist_ok=True)
                wrapper.write_text("trusted npm wrapper", encoding="utf-8")
                entry.parent.mkdir(parents=True, exist_ok=True)
                entry.write_text("// trusted package entry", encoding="utf-8")
                runner = RecordingRunner([CommandResult(0, "Logged in", "")])

                def fake_which(name):
                    if name == "node":
                        return str(node)
                    return None

                with mock.patch("naver_place_news.subscription_ai.shutil.which", side_effect=fake_which):
                    provider = provider_class(
                        executable=str(wrapper),
                        scratch_root=self.scratch_root,
                        runner=runner,
                    )
                provider.status()

                self.assertEqual(runner.calls[0]["argv"][:2], (str(node), str(entry)))

    def test_windows_npm_wrapper_without_node_entry_or_git_bash_is_safely_unavailable(self):
        with tempfile.TemporaryDirectory(dir=".") as raw_dir:
            root = Path(raw_dir)
            wrapper = root / "claude.cmd"
            wrapper.write_text("@rem npm wrapper", encoding="utf-8")
            runner = RecordingRunner([])
            with mock.patch(
                "naver_place_news.subscription_ai.shutil.which",
                side_effect=lambda name: "C:/Windows/System32/bash.exe" if name == "bash" else None,
            ):
                provider = ClaudeCliProvider(
                    executable=str(wrapper),
                    scratch_root=root / "scratch",
                    runner=runner,
                )

            self.assertEqual(provider.status()["status"], "UNAVAILABLE")
            self.assertEqual(runner.calls, [])
            with self.assertRaises(ProviderUnavailable):
                provider.login_argv()

    def test_claude_npm_wrapper_prefers_packaged_native_executable(self):
        npm = self.scratch_root / "npm-native"
        wrapper = npm / "claude.cmd"
        native = npm / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text("@rem npm wrapper", encoding="utf-8")
        native.parent.mkdir(parents=True, exist_ok=True)
        native.write_bytes(b"")
        runner = RecordingRunner([CommandResult(1, "Not logged in", "")])

        with mock.patch("naver_place_news.subscription_ai.shutil.which", return_value=None):
            provider = ClaudeCliProvider(
                executable=str(wrapper),
                scratch_root=self.scratch_root,
                runner=runner,
            )
        status = provider.status()

        self.assertEqual(status["status"], "LOGIN_REQUIRED")
        self.assertEqual(runner.calls[0]["argv"][0], str(native))

    def test_explicit_login_launch_uses_only_selected_provider_safe_argv(self):
        launched = []
        codex = CodexCliProvider(executable="C:/tools/codex.exe", scratch_root=self.scratch_root)
        claude = ClaudeCliProvider(executable="C:/tools/claude.exe", scratch_root=self.scratch_root)
        service = SubscriptionAiService(
            {"codex": codex, "claude": claude},
            login_process_launcher=lambda argv, cwd: launched.append((argv, cwd)),
        )

        codex_result = service.start_login("codex")
        claude_result = service.start_login("claude")

        self.assertEqual(codex_result, {"provider": "codex", "status": "LOGIN_STARTED"})
        self.assertEqual(claude_result, {"provider": "claude", "status": "LOGIN_STARTED"})
        self.assertEqual(launched[0][0], ("C:/tools/codex.exe", "login"))
        self.assertEqual(launched[1][0], ("C:/tools/claude.exe", "auth", "login"))
        self.assertEqual(launched[0][1], self.scratch_root.resolve())
        self.assertNotIn("prompt", json.dumps(launched, default=str).casefold())
        with self.assertRaises(ProviderUnavailable):
            service.start_login("other")


class FakeProvider:
    def __init__(self, provider_id: str, outputs: list[dict[str, object]], status: str = "READY"):
        self.provider_id = provider_id
        self.outputs = list(outputs)
        self.status_value = status
        self.calls: list[dict[str, object]] = []

    def status(self) -> dict[str, object]:
        return {"provider": self.provider_id, "label": self.provider_id.title(), "status": self.status_value}

    def generate(self, *, role: str, prompt: str, schema: dict[str, object]) -> ProviderResult:
        self.calls.append({"role": role, "prompt": prompt, "schema": schema})
        if not self.outputs:
            raise AssertionError("unexpected AI generation call")
        return ProviderResult(self.provider_id, f"{self.provider_id}-subscription-default", self.outputs.pop(0))


class SubscriptionAiServiceTests(unittest.TestCase):
    def setUp(self):
        self.identity = {
            "display_name": "해봄식당",
            "category": "한식",
            "description": "제철 채소와 집밥 메뉴를 준비합니다.",
            "address": "서울시 종로구 한길 1",
            "offerings": ["제철 비빔밥", "된장찌개"],
            "identity_keywords": ["제철 비빔밥", "집밥"],
            "amenities": ["예약", "단체 이용"],
            "keyword_reviews": [{"keyword": "재료가 신선해요", "count": 120}],
            "tone": "담백하고 친근하게",
            "source_claims": [
                {"claim_id": "name-claim", "field": "NAME", "text": "해봄식당"},
                {"claim_id": "category-claim", "field": "CATEGORY", "text": "한식"},
                {
                    "claim_id": "description-claim",
                    "field": "DESCRIPTION",
                    "text": "제철 채소와 집밥 메뉴를 준비합니다.",
                },
                {"claim_id": "address-claim", "field": "ADDRESS", "text": "서울시 종로구 한길 1"},
                {"claim_id": "offering-claim", "field": "OFFERING", "text": "제철 비빔밥"},
                {"claim_id": "offering-claim-2", "field": "OFFERING", "text": "된장찌개"},
            ],
        }

    @staticmethod
    def ready_angles(count: int = 12, *, start_month: int = 1) -> list[dict[str, object]]:
        return [
            {
                "month": month,
                "angle_id": f"angle-{month}",
                "focus": f"제철 비빔밥의 {month}월 장면",
                "evidence_ids": ["name-claim", "offering-claim"],
                "avoid": ["검증되지 않은 할인"],
            }
            for month in range(start_month, start_month + count)
        ]

    @staticmethod
    def ready_materials(count: int = 12, *, start_month: int = 1) -> list[dict[str, object]]:
        return [
            {
                "month": month,
                "title": f"{month}월 해봄식당 제철 한 끼",
                "body": f"해봄식당에서 제철 비빔밥을 준비하는 {month}월의 식탁 이야기를 전해요.",
                "evidence_ids": ["name-claim", "offering-claim"],
            }
            for month in range(start_month, start_month + count)
        ]

    def test_provider_statuses_cache_reuses_one_probe_burst(self):
        provider = FakeProvider("codex", [])
        calls = []

        def status():
            calls.append("status")
            return {"provider": "codex", "label": "Codex", "status": "READY"}

        provider.status = status
        service = SubscriptionAiService({"codex": provider})

        first = service.provider_statuses()
        second = service.provider_statuses()

        self.assertEqual(first, second)
        self.assertEqual(calls, ["status"])

    def test_provider_statuses_strips_untrusted_extra_fields_and_normalizes_label(self):
        provider = FakeProvider("codex", [])
        provider.status = lambda: {
            "provider": "codex",
            "label": "Codex at C:/secret/path",
            "status": "READY",
            "token": "must-not-leak",
            "stdout": "must-not-leak",
        }

        statuses = SubscriptionAiService({"codex": provider}).provider_statuses()

        self.assertEqual(statuses, [{"provider": "codex", "label": "Codex", "status": "READY"}])

    def test_provider_statuses_isolates_os_error_to_one_unavailable_provider(self):
        broken = FakeProvider("codex", [])
        ready = FakeProvider("claude", [])

        def raise_os_error():
            raise OSError("local scratch failure with path")

        broken.status = raise_os_error

        statuses = SubscriptionAiService({"codex": broken, "claude": ready}).provider_statuses()

        self.assertEqual(
            statuses,
            [
                {"provider": "codex", "label": "Codex", "status": "UNAVAILABLE"},
                {"provider": "claude", "label": "Claude", "status": "READY"},
            ],
        )

    def test_generate_returns_at_most_three_questions_without_calling_writer(self):
        provider = FakeProvider(
            "codex",
            [
                {
                    "status": "NEEDS_INPUT",
                    "questions": [
                        {"question_id": "signature", "question": "가장 알리고 싶은 메뉴는 무엇인가요?", "reason": "대표 소재 필요"},
                        {"question_id": "occasion", "question": "어떤 손님이 자주 오나요?", "reason": "방문 장면 필요"},
                    ],
                    "angles": [],
                }
            ],
        )
        service = SubscriptionAiService({"codex": provider})

        result = service.generate_materials(
            provider_id="codex",
            identity=self.identity,
            answers=[],
            forbidden_terms=[],
        )

        self.assertEqual(result["status"], "NEEDS_INPUT")
        self.assertEqual(result["scope"], "PREVIEW_ONLY")
        self.assertEqual(len(result["questions"]), 2)
        self.assertEqual(result["materials"], [])
        self.assertEqual([call["role"] for call in provider.calls], ["CONTENT_PLANNER"])

    def test_planner_rejects_price_discount_or_event_questions(self):
        provider = FakeProvider(
            "codex",
            [
                {
                    "status": "NEEDS_INPUT",
                    "questions": [
                        {
                            "question_id": "promotion",
                            "question": "9,000원 할인 행사를 진행하나요?",
                            "reason": "가격 혜택 확인",
                        }
                    ],
                    "angles": [],
                }
            ],
        )

        with self.assertRaisesRegex(AiOutputRejected, "claim"):
            SubscriptionAiService({"codex": provider}).generate_materials(
                provider_id="codex", identity=self.identity, answers=[], forbidden_terms=[]
            )

    def test_generate_rejects_more_than_three_questions(self):
        questions = [
            {"question_id": f"q{index}", "question": f"질문 {index}입니다", "reason": "고유성 필요"}
            for index in range(4)
        ]
        provider = FakeProvider("codex", [{"status": "NEEDS_INPUT", "questions": questions, "angles": []}])

        with self.assertRaisesRegex(AiOutputRejected, "questions"):
            SubscriptionAiService({"codex": provider}).generate_materials(
                provider_id="codex", identity=self.identity, answers=[], forbidden_terms=[]
            )

    def test_generate_rejects_questions_that_exceed_three_total_question_answer_rounds(self):
        provider = FakeProvider(
            "codex",
            [
                {
                    "status": "NEEDS_INPUT",
                    "questions": [
                        {"question_id": "q3", "question": "세 번째 추가 질문입니다.", "reason": "고유성 필요"},
                        {"question_id": "q4", "question": "네 번째 추가 질문입니다.", "reason": "고유성 필요"},
                    ],
                    "angles": [],
                }
            ],
        )

        with self.assertRaisesRegex(AiOutputRejected, "question budget"):
            SubscriptionAiService({"codex": provider}).generate_materials(
                provider_id="codex",
                identity=self.identity,
                answers=[
                    {"question_id": "q1", "answer": "첫 번째 답변입니다."},
                    {"question_id": "q2", "answer": "두 번째 답변입니다."},
                ],
                forbidden_terms=[],
            )

    def test_generate_runs_planner_then_writer_for_twelve_grounded_unique_materials(self):
        provider = FakeProvider(
            "codex",
            [
                {"status": "READY", "questions": [], "angles": self.ready_angles()},
                {"materials": self.ready_materials()},
            ],
        )
        service = SubscriptionAiService({"codex": provider})

        result = service.generate_materials(
            provider_id="codex", identity=self.identity, answers=[], forbidden_terms=["최고"]
        )

        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["provider"], "codex")
        self.assertEqual(result["model"], "codex-subscription-default")
        self.assertEqual([item["month"] for item in result["materials"]], list(range(1, 13)))
        self.assertEqual(len({item["body"] for item in result["materials"]}), 12)
        self.assertTrue(all("해봄식당" in item["title"] + item["body"] for item in result["materials"]))
        self.assertTrue(all("제철 비빔밥" in item["title"] + item["body"] for item in result["materials"]))
        self.assertEqual([call["role"] for call in provider.calls], ["CONTENT_PLANNER", "WRITER"])
        self.assertEqual(len(result["input_hash"]), 64)

    def test_normalized_answers_are_used_for_hash_and_planner_prompt(self):
        output = {
            "status": "NEEDS_INPUT",
            "questions": [
                {"question_id": "q2", "question": "방문 장면을 알려 주세요.", "reason": "고유성 필요"}
            ],
            "angles": [],
        }
        raw_provider = FakeProvider("codex", [output])
        normalized_provider = FakeProvider("codex", [output])
        raw_answer = "A" + (" " * 10_000) + "B"

        raw_result = SubscriptionAiService({"codex": raw_provider}).generate_materials(
            provider_id="codex",
            identity=self.identity,
            answers=[{"question_id": "q1", "answer": raw_answer}],
            forbidden_terms=[],
        )
        normalized_result = SubscriptionAiService({"codex": normalized_provider}).generate_materials(
            provider_id="codex",
            identity=self.identity,
            answers=[{"question_id": "q1", "answer": "A B"}],
            forbidden_terms=[],
        )

        self.assertEqual(raw_result["input_hash"], normalized_result["input_hash"])
        self.assertIn('\"answer\":\"A B\"', raw_provider.calls[0]["prompt"])
        self.assertNotIn(" " * 100, raw_provider.calls[0]["prompt"])

    def test_writer_accepts_grounded_compound_noun_paraphrase_with_evidence_id(self):
        materials = [
            {
                "month": month,
                "title": f"{month}월 해봄식당 비빔밥 소식",
                "body": f"해봄식당에서 비빔밥을 중심으로 {month}월의 차분한 한 끼를 준비합니다.",
                "evidence_ids": ["name-claim", "offering-claim"],
            }
            for month in range(1, 13)
        ]
        provider = FakeProvider(
            "codex",
            [
                {"status": "READY", "questions": [], "angles": self.ready_angles()},
                {"materials": materials},
            ],
        )

        result = SubscriptionAiService({"codex": provider}).generate_materials(
            provider_id="codex", identity=self.identity, answers=[], forbidden_terms=[]
        )

        self.assertEqual(result["status"], "READY")
        self.assertTrue(all("제철 비빔밥" not in item["body"] for item in result["materials"]))

    def test_selected_provider_login_failure_does_not_call_ready_alternative(self):
        codex = FakeProvider("codex", [], status="LOGIN_REQUIRED")
        claude = FakeProvider("claude", [], status="READY")
        service = SubscriptionAiService({"codex": codex, "claude": claude})

        with self.assertRaises(ProviderLoginRequired):
            service.generate_materials(
                provider_id="codex", identity=self.identity, answers=[], forbidden_terms=[]
            )

        self.assertEqual(codex.calls, [])
        self.assertEqual(claude.calls, [])

    def test_regenerate_replaces_only_requested_month(self):
        provider = FakeProvider(
            "claude",
            [
                {"status": "READY", "questions": [], "angles": self.ready_angles(1, start_month=5)},
                {"materials": self.ready_materials(1, start_month=5)},
            ],
        )
        existing = self.ready_materials()
        service = SubscriptionAiService({"claude": provider})

        result = service.regenerate_month(
            provider_id="claude",
            identity=self.identity,
            answers=[{"question_id": "occasion", "answer": "가족과 조용히 먹는 저녁"}],
            month=5,
            existing_materials=existing,
            user_direction="예약 안내 말고 제철 식재료를 강조해 주세요.",
            forbidden_terms=[],
        )

        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["material"]["month"], 5)
        self.assertEqual([call["role"] for call in provider.calls], ["CONTENT_PLANNER", "WRITER"])
        self.assertIn("가족과 조용히 먹는 저녁", provider.calls[0]["prompt"])
        self.assertIn("예약 안내 말고 제철 식재료", provider.calls[0]["prompt"])

    def test_writer_rejects_price_discount_and_event_not_present_in_referenced_evidence(self):
        materials = self.ready_materials()
        for item in materials:
            item["body"] += " 지금 9,000원 할인 행사를 진행합니다."
        provider = FakeProvider(
            "codex",
            [
                {"status": "READY", "questions": [], "angles": self.ready_angles()},
                {"materials": materials},
            ],
        )

        with self.assertRaisesRegex(AiOutputRejected, "claim"):
            SubscriptionAiService({"codex": provider}).generate_materials(
                provider_id="codex", identity=self.identity, answers=[], forbidden_terms=[]
            )

    def test_writer_output_rejects_unknown_evidence_or_missing_store_anchor(self):
        materials = self.ready_materials()
        materials[0] = {
            "month": 1,
            "title": "1월의 따뜻한 한 끼",
            "body": "따뜻한 메뉴를 천천히 준비하는 겨울 식탁 이야기입니다.",
            "evidence_ids": ["unknown-claim"],
        }
        provider = FakeProvider(
            "codex",
            [
                {"status": "READY", "questions": [], "angles": self.ready_angles()},
                {"materials": materials},
            ],
        )

        with self.assertRaisesRegex(AiOutputRejected, "evidence|anchor"):
            SubscriptionAiService({"codex": provider}).generate_materials(
                provider_id="codex", identity=self.identity, answers=[], forbidden_terms=[]
            )


if __name__ == "__main__":
    unittest.main()
