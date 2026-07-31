from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Protocol


_AUTO_EXECUTABLE = object()
_SUPPORTED_CODEX_VERSION = "codex-cli 0.144.6"
_CODEX_DISABLED_FEATURES = (
    "shell_tool",
    "shell_snapshot",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "in_app_browser",
    "computer_use",
    "apps",
    "enable_mcp_apps",
    "code_mode",
    "code_mode_host",
    "image_generation",
    "multi_agent",
    "multi_agent_v2",
    "hooks",
    "plugin_sharing",
    "remote_plugin",
    "request_permissions_tool",
    "skill_mcp_dependency_install",
    "tool_call_mcp_elicitation",
    "tool_suggest",
    "workspace_dependencies",
)
_CODEX_TOOL_DISABLE_ARGV = tuple(
    argument for feature in _CODEX_DISABLED_FEATURES for argument in ("--disable", feature)
)
_STATUS_CACHE_SECONDS = 5.0


class SubscriptionAiError(RuntimeError):
    """Base class for sanitized subscription-AI failures."""


class ProviderExecutionError(SubscriptionAiError):
    pass


class ProviderLoginRequired(SubscriptionAiError):
    pass


class ProviderUnavailable(SubscriptionAiError):
    pass


class AiOutputRejected(SubscriptionAiError):
    pass


class AiBusy(SubscriptionAiError):
    pass


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class ProviderResult:
    provider: str
    model: str | None
    output: dict[str, object]


class CommandRunner(Protocol):
    def __call__(
        self,
        argv: tuple[str, ...],
        *,
        input_text: str,
        timeout_seconds: int,
        cwd: Path,
    ) -> CommandResult: ...


class SubscriptionAiProvider(Protocol):
    provider_id: str
    scratch_root: Path

    def status(self) -> dict[str, object]: ...

    def generate(self, *, role: str, prompt: str, schema: dict[str, object]) -> ProviderResult: ...

    def login_argv(self) -> tuple[str, ...]: ...


def _sanitized_process_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    source = os.environ if environ is None else environ
    blocked_prefixes = ("OPENAI_", "ANTHROPIC_", "AWS_", "AZURE_", "GOOGLE_", "CLAUDE_CODE_USE_")
    blocked_fragments = ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "AUTHORIZATION", "COOKIE", "CREDENTIAL")
    blocked_names = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}
    return {
        key: value
        for key, value in source.items()
        if not key.upper().startswith(blocked_prefixes)
        and not any(fragment in key.upper() for fragment in blocked_fragments)
        and key.upper() not in blocked_names
    }


def _default_runner(
    argv: tuple[str, ...],
    *,
    input_text: str,
    timeout_seconds: int,
    cwd: Path,
) -> CommandResult:
    try:
        completed = subprocess.run(
            argv,
            input=input_text,
            text=True,
            encoding="utf-8",
            errors="strict",
            capture_output=True,
            timeout=timeout_seconds,
            cwd=cwd,
            env=_sanitized_process_environment(),
            shell=False,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise ProviderExecutionError("subscription AI process failed") from exc
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


LoginProcessLauncher = Callable[[tuple[str, ...], Path], None]


def discover_cli_executable(
    command: str,
    *,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> str | None:
    if command not in {"codex", "claude"}:
        raise ValueError("unsupported subscription CLI")
    resolver = shutil.which if which is None else which
    found = resolver(command)
    if found:
        return found
    values = os.environ if environ is None else environ
    appdata = values.get("APPDATA", "").strip()
    if appdata:
        npm_root = Path(appdata).expanduser() / "npm"
        for suffix in (".exe", ".cmd", ""):
            candidate = npm_root / f"{command}{suffix}"
            if candidate.is_file():
                return str(candidate.resolve())
    return None


def _launch_login_process(argv: tuple[str, ...], cwd: Path) -> None:
    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    try:
        subprocess.Popen(  # noqa: S603 - provider-owned argv, no prompt or store data
            argv,
            cwd=cwd,
            env=_sanitized_process_environment(),
            shell=False,
            close_fds=True,
            creationflags=creationflags,
        )
    except OSError as exc:
        raise ProviderExecutionError("AI login process failed") from exc


def _status_payload(provider: str, label: str, status: str) -> dict[str, object]:
    return {
        "provider": provider,
        "label": label,
        "status": status,
    }


def _codex_subscription_login_state(stdout: str, stderr: str) -> bool | None:
    lines = [line.strip().casefold() for line in f"{stdout}\n{stderr}".splitlines() if line.strip()]
    if any("not logged in" in line for line in lines):
        return False
    if any(line == "logged in using chatgpt" for line in lines):
        return True
    return None


def _claude_subscription_login_state(stdout: str, stderr: str) -> bool | None:
    status_text = f"{stdout}\n{stderr}".casefold()
    if "not logged in" in status_text or "login required" in status_text or "not authenticated" in status_text:
        return False
    try:
        value = json.loads(stdout)
    except (TypeError, json.JSONDecodeError):
        return None
    if type(value) is not dict or type(value.get("loggedIn")) is not bool:
        return None
    if value["loggedIn"] is False:
        return False
    auth_method = re.sub(r"[^a-z0-9]", "", str(value.get("authMethod", "")).casefold())
    api_provider = re.sub(r"[^a-z0-9]", "", str(value.get("apiProvider", "")).casefold())
    if auth_method in {"oauth", "oauthlogin", "claudeai", "subscription"} and api_provider == "firstparty":
        return True
    return None


def _command_prefix(executable: str | None | object) -> tuple[str, ...]:
    if type(executable) is not str or not executable:
        return ()
    path = Path(executable)
    if path.suffix.casefold() == ".cmd":
        if path.stem.casefold() == "claude":
            native = path.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
            if native.is_file():
                return (str(native),)
        package_entries = {
            "codex": path.parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js",
            "claude": path.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js",
        }
        entry = package_entries.get(path.stem.casefold())
        node = shutil.which("node")
        if entry is not None and entry.is_file() and node:
            return (node, str(entry))
        extensionless = path.with_suffix("")
        bash = shutil.which("bash")
        compatible_bash = type(bash) is str and any(
            marker in bash.replace("/", "\\").casefold()
            for marker in ("\\git\\", "\\msys", "\\cygwin")
        )
        if extensionless.is_file() and compatible_bash:
            return (bash, str(extensionless))
        return ()
    return (executable,)


class CodexCliProvider:
    provider_id = "codex"
    label = "Codex"

    def __init__(
        self,
        *,
        executable: str | None | object = _AUTO_EXECUTABLE,
        scratch_root: Path = Path("var/ai-runtime"),
        runner: CommandRunner = _default_runner,
        timeout_seconds: int = 120,
    ):
        self._auto_discover = executable is _AUTO_EXECUTABLE
        self.executable = discover_cli_executable("codex") if self._auto_discover else executable
        self._command = _command_prefix(self.executable)
        self._version_command: tuple[str, ...] | None = None
        self._version_supported = False
        self.scratch_root = Path(scratch_root).resolve()
        self.runner = runner
        self.timeout_seconds = timeout_seconds

    def _refresh_auto_command(self) -> None:
        if self._auto_discover:
            self.executable = discover_cli_executable("codex")
            next_command = _command_prefix(self.executable)
            if next_command != self._command:
                self._version_command = None
                self._version_supported = False
            self._command = next_command

    def _has_supported_version(self) -> bool:
        if not self._command:
            return False
        if self._version_command == self._command:
            return self._version_supported
        result = self.runner(
            (*self._command, "--version"),
            input_text="",
            timeout_seconds=10,
            cwd=self.scratch_root,
        )
        self._version_command = self._command
        self._version_supported = result.returncode == 0 and result.stdout.strip() == _SUPPORTED_CODEX_VERSION
        return self._version_supported

    def status(self) -> dict[str, object]:
        self._refresh_auto_command()
        if not self._command:
            return _status_payload(self.provider_id, self.label, "UNAVAILABLE")
        self.scratch_root.mkdir(parents=True, exist_ok=True)
        if not self._has_supported_version():
            return _status_payload(self.provider_id, self.label, "UNAVAILABLE")
        result = self.runner(
            (*self._command, "login", "status"),
            input_text="",
            timeout_seconds=10,
            cwd=self.scratch_root,
        )
        login_state = _codex_subscription_login_state(result.stdout, result.stderr)
        if result.returncode == 0 and login_state is True:
            return _status_payload(self.provider_id, self.label, "READY")
        if login_state is False:
            return _status_payload(self.provider_id, self.label, "LOGIN_REQUIRED")
        return _status_payload(self.provider_id, self.label, "UNAVAILABLE")

    def login_argv(self) -> tuple[str, ...]:
        self._refresh_auto_command()
        if not self._command:
            raise ProviderUnavailable("AI provider is unavailable")
        return (*self._command, "login")

    def generate(self, *, role: str, prompt: str, schema: dict[str, object]) -> ProviderResult:
        self._refresh_auto_command()
        if not self._command:
            raise ProviderExecutionError("codex generation failed")
        self.scratch_root.mkdir(parents=True, exist_ok=True)
        if not self._has_supported_version():
            raise ProviderExecutionError("codex generation failed")
        with tempfile.TemporaryDirectory(dir=self.scratch_root, prefix="codex-") as raw_dir:
            run_dir = Path(raw_dir)
            schema_path = run_dir / "output-schema.json"
            output_path = run_dir / "last-message.json"
            schema_path.write_text(
                json.dumps(schema, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                encoding="utf-8",
            )
            result = self.runner(
                (
                    *self._command,
                    "exec",
                    "--skip-git-repo-check",
                    "--ephemeral",
                    "--ignore-user-config",
                    "--ignore-rules",
                    "--strict-config",
                    *_CODEX_TOOL_DISABLE_ARGV,
                    "--sandbox",
                    "read-only",
                    "--color",
                    "never",
                    "--output-schema",
                    str(schema_path),
                    "--output-last-message",
                    str(output_path),
                    "-",
                ),
                input_text=prompt,
                timeout_seconds=self.timeout_seconds,
                cwd=run_dir,
            )
            if result.returncode != 0 or not output_path.is_file():
                raise ProviderExecutionError("codex generation failed")
            try:
                value = json.loads(output_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ProviderExecutionError("codex generation failed") from exc
        if type(value) is not dict:
            raise ProviderExecutionError("codex generation failed")
        return ProviderResult(self.provider_id, None, value)


class ClaudeCliProvider:
    provider_id = "claude"
    label = "Claude"

    def __init__(
        self,
        *,
        executable: str | None | object = _AUTO_EXECUTABLE,
        scratch_root: Path = Path("var/ai-runtime"),
        runner: CommandRunner = _default_runner,
        timeout_seconds: int = 120,
    ):
        self._auto_discover = executable is _AUTO_EXECUTABLE
        self.executable = discover_cli_executable("claude") if self._auto_discover else executable
        self._command = _command_prefix(self.executable)
        self.scratch_root = Path(scratch_root).resolve()
        self.runner = runner
        self.timeout_seconds = timeout_seconds

    def _refresh_auto_command(self) -> None:
        if self._auto_discover:
            self.executable = discover_cli_executable("claude")
            self._command = _command_prefix(self.executable)

    def status(self) -> dict[str, object]:
        self._refresh_auto_command()
        if not self._command:
            return _status_payload(self.provider_id, self.label, "UNAVAILABLE")
        self.scratch_root.mkdir(parents=True, exist_ok=True)
        result = self.runner(
            (*self._command, "auth", "status", "--json"),
            input_text="",
            timeout_seconds=10,
            cwd=self.scratch_root,
        )
        login_state = _claude_subscription_login_state(result.stdout, result.stderr)
        if result.returncode == 0 and login_state is True:
            return _status_payload(self.provider_id, self.label, "READY")
        if login_state is False:
            return _status_payload(self.provider_id, self.label, "LOGIN_REQUIRED")
        return _status_payload(self.provider_id, self.label, "UNAVAILABLE")

    def login_argv(self) -> tuple[str, ...]:
        self._refresh_auto_command()
        if not self._command:
            raise ProviderUnavailable("AI provider is unavailable")
        return (*self._command, "auth", "login")

    def generate(self, *, role: str, prompt: str, schema: dict[str, object]) -> ProviderResult:
        self._refresh_auto_command()
        if not self._command:
            raise ProviderExecutionError("claude generation failed")
        self.scratch_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.scratch_root, prefix="claude-") as raw_dir:
            run_dir = Path(raw_dir)
            schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            result = self.runner(
                (
                    *self._command,
                    "-p",
                    "--safe-mode",
                    "--disable-slash-commands",
                    "--no-chrome",
                    "--tools",
                    "",
                    "--output-format",
                    "json",
                    "--json-schema",
                    schema_text,
                    "--no-session-persistence",
                    "--permission-mode",
                    "dontAsk",
                    "--max-turns",
                    "1",
                ),
                input_text=prompt,
                timeout_seconds=self.timeout_seconds,
                cwd=run_dir,
            )
        if result.returncode != 0:
            raise ProviderExecutionError("claude generation failed")
        try:
            outer = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise ProviderExecutionError("claude generation failed") from exc
        if type(outer) is not dict or type(outer.get("structured_output")) is not dict:
            raise ProviderExecutionError("claude generation failed")
        model = None
        model_usage = outer.get("modelUsage")
        if type(model_usage) is dict and model_usage:
            first_model = next(iter(model_usage))
            if type(first_model) is str:
                model = first_model
        return ProviderResult(self.provider_id, model, outer["structured_output"])


_PLANNER_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["status", "questions", "angles"],
    "properties": {
        "status": {"type": "string", "enum": ["READY", "NEEDS_INPUT"]},
        "questions": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["question_id", "question", "reason"],
                "properties": {
                    "question_id": {"type": "string"},
                    "question": {"type": "string"},
                    "reason": {"type": "string"},
                },
            },
        },
        "angles": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["month", "angle_id", "focus", "evidence_ids", "avoid"],
                "properties": {
                    "month": {"type": "integer", "minimum": 1, "maximum": 12},
                    "angle_id": {"type": "string"},
                    "focus": {"type": "string"},
                    "evidence_ids": {"type": "array", "items": {"type": "string"}},
                    "avoid": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}

_WRITER_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["materials"],
    "properties": {
        "materials": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["month", "title", "body", "evidence_ids"],
                "properties": {
                    "month": {"type": "integer", "minimum": 1, "maximum": 12},
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "evidence_ids": {"type": "array", "items": {"type": "string"}},
                },
            },
        }
    },
}

_BLOCKED_COPY = (
    "최고",
    "무조건",
    "많은 사랑 부탁드립니다",
    "특별한 경험",
    "확인됩니다",
    "정보가 확인됩니다",
)
_CLAIM_PATTERNS = (
    re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:원|천원|만원|억원)"),
    re.compile(r"\d+(?:\.\d+)?\s*(?:%|퍼센트)"),
    re.compile(r"(?:가격|할인|세일|이벤트|행사|무료|증정|쿠폰|특가|혜택)"),
)
_ANCHOR_TOKEN_PATTERN = re.compile(r"[0-9A-Za-z가-힣]{2,}")
_GENERIC_ANCHOR_TOKENS = frozenset(("매장", "식당", "한식", "카페", "메뉴", "서비스", "주소", "소개"))


class SubscriptionAiService:
    prompt_version = "subscription-ai-materials.v1"
    schema_version = "material-plan.v1"

    def __init__(
        self,
        providers: dict[str, SubscriptionAiProvider],
        *,
        login_process_launcher: LoginProcessLauncher = _launch_login_process,
    ):
        if not providers or any(key != provider.provider_id for key, provider in providers.items()):
            raise ValueError("provider registry is invalid")
        self.providers = dict(providers)
        self._login_process_launcher = login_process_launcher
        self._job_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._status_cache_at = 0.0
        self._status_cache: tuple[dict[str, object], ...] = ()

    def provider_statuses(self) -> list[dict[str, object]]:
        with self._status_lock:
            now = time.monotonic()
            if self._status_cache and now - self._status_cache_at < _STATUS_CACHE_SECONDS:
                return [dict(item) for item in self._status_cache]
            statuses: list[dict[str, object]] = []
            for provider_id in sorted(self.providers, key=lambda value: (value != "codex", value)):
                provider = self.providers[provider_id]
                label = {"codex": "Codex", "claude": "Claude"}.get(provider_id, provider_id.title())
                try:
                    status = provider.status()
                except (SubscriptionAiError, OSError):
                    status = None
                status_value = (
                    status.get("status")
                    if type(status) is dict and status.get("provider") == provider_id
                    else None
                )
                if status_value not in {"READY", "LOGIN_REQUIRED", "UNAVAILABLE"}:
                    status_value = "UNAVAILABLE"
                statuses.append(_status_payload(provider_id, label, status_value))
            self._status_cache = tuple(dict(item) for item in statuses)
            self._status_cache_at = now
            return [dict(item) for item in self._status_cache]

    def _invalidate_status_cache(self) -> None:
        with self._status_lock:
            self._status_cache = ()
            self._status_cache_at = 0.0

    def start_login(self, provider_id: str) -> dict[str, str]:
        if type(provider_id) is not str or provider_id not in self.providers:
            raise ProviderUnavailable("AI provider is unavailable")
        provider = self.providers[provider_id]
        try:
            argv = provider.login_argv()
        except (AttributeError, ProviderUnavailable) as exc:
            raise ProviderUnavailable("AI provider is unavailable") from exc
        provider.scratch_root.mkdir(parents=True, exist_ok=True)
        self._login_process_launcher(argv, provider.scratch_root)
        self._invalidate_status_cache()
        return {"provider": provider_id, "status": "LOGIN_STARTED"}

    def generate_materials(
        self,
        *,
        provider_id: str,
        identity: dict[str, object],
        answers: list[dict[str, object]],
        forbidden_terms: list[str],
    ) -> dict[str, object]:
        return self._generate(
            provider_id=provider_id,
            identity=identity,
            answers=answers,
            forbidden_terms=forbidden_terms,
            target_months=list(range(1, 13)),
            existing_materials=[],
            user_direction="",
            regenerate=False,
        )

    def regenerate_month(
        self,
        *,
        provider_id: str,
        identity: dict[str, object],
        answers: list[dict[str, object]],
        month: int,
        existing_materials: list[dict[str, object]],
        user_direction: str,
        forbidden_terms: list[str],
    ) -> dict[str, object]:
        if type(month) is not int or not 1 <= month <= 12:
            raise ValueError("month is invalid")
        if type(existing_materials) is not list or len(existing_materials) != 12:
            raise ValueError("existing materials must contain twelve months")
        compact_existing = []
        for item in existing_materials:
            if type(item) is not dict or type(item.get("month")) is not int:
                raise ValueError("existing material is invalid")
            compact_existing.append(
                {
                    "month": item["month"],
                    "title": _bounded_text("title", item.get("title"), 40),
                    "body": _bounded_text("body", item.get("body"), 1000),
                }
            )
        direction = _optional_text("user_direction", user_direction, 500)
        result = self._generate(
            provider_id=provider_id,
            identity=identity,
            answers=answers,
            forbidden_terms=forbidden_terms,
            target_months=[month],
            existing_materials=compact_existing,
            user_direction=direction,
            regenerate=True,
        )
        if result["status"] == "NEEDS_INPUT":
            return result | {"material": None}
        materials = result.pop("materials")
        return result | {"material": materials[0]}

    def _generate(
        self,
        *,
        provider_id: str,
        identity: dict[str, object],
        answers: list[dict[str, object]],
        forbidden_terms: list[str],
        target_months: list[int],
        existing_materials: list[dict[str, object]],
        user_direction: str,
        regenerate: bool,
    ) -> dict[str, object]:
        if not self._job_lock.acquire(blocking=False):
            raise AiBusy("subscription AI is busy")
        try:
            provider = self._ready_provider(provider_id)
            normalized_identity, evidence, normalized_answers = _identity_bundle(identity, answers)
            blocked = _forbidden_terms(forbidden_terms)
            input_value = {
                "provider": provider_id,
                "identity": normalized_identity,
                "answers": normalized_answers,
                "forbidden_terms": blocked,
                "target_months": target_months,
                "existing_materials": existing_materials,
                "user_direction": user_direction,
                "mode": "REGENERATE_MONTH" if regenerate else "GENERATE_12",
            }
            input_hash = _input_hash(input_value)
            planner_payload = {
                "task": input_value["mode"],
                "target_months": target_months,
                "identity": normalized_identity,
                "evidence": list(evidence.values()),
                "answers": normalized_answers,
                "existing_materials": existing_materials,
                "user_direction": user_direction,
                "rules": {
                    "max_questions": 3,
                    "no_unverified_prices_discounts_events": True,
                    "no_chain_of_thought": True,
                    "distinct_from_existing_months": True,
                },
            }
            planner = provider.generate(
                role="CONTENT_PLANNER",
                prompt=_prompt("CONTENT_PLANNER", planner_payload),
                schema=_PLANNER_SCHEMA,
            )
            plan = _validate_plan(planner.output, target_months, evidence)
            if plan["status"] == "NEEDS_INPUT" and len(normalized_answers) + len(plan["questions"]) > 3:
                raise AiOutputRejected("planner question budget is exhausted")
            common = {
                "scope": "PREVIEW_ONLY",
                "provider": provider_id,
                "model": planner.model,
                "input_hash": input_hash,
                "prompt_version": self.prompt_version,
                "schema_version": self.schema_version,
                "automatic_fallback": False,
            }
            if plan["status"] == "NEEDS_INPUT":
                return common | {
                    "status": "NEEDS_INPUT",
                    "questions": plan["questions"],
                    "materials": [],
                }
            writer_payload = {
                "task": input_value["mode"],
                "target_months": target_months,
                "identity": normalized_identity,
                "evidence": list(evidence.values()),
                "angles": plan["angles"],
                "existing_materials": existing_materials,
                "user_direction": user_direction,
                "forbidden_terms": blocked,
                "rules": {
                    "title_chars": [5, 40],
                    "body_chars": [20, 1000],
                    "include_store_name": True,
                    "include_exact_evidence_anchor": True,
                    "no_chain_of_thought": True,
                },
            }
            writer = provider.generate(
                role="WRITER",
                prompt=_prompt("WRITER", writer_payload),
                schema=_WRITER_SCHEMA,
            )
            materials = _validate_materials(
                writer.output,
                target_months=target_months,
                evidence=evidence,
                display_name=normalized_identity["display_name"],
                forbidden_terms=blocked,
            )
            return common | {
                "status": "READY",
                "questions": [],
                "model": writer.model or planner.model,
                "materials": materials,
            }
        finally:
            self._job_lock.release()

    def _ready_provider(self, provider_id: str) -> SubscriptionAiProvider:
        if type(provider_id) is not str or provider_id not in self.providers:
            raise ProviderUnavailable("AI provider is unavailable")
        provider = self.providers[provider_id]
        status = provider.status()
        if type(status) is not dict or status.get("provider") != provider_id:
            raise ProviderUnavailable("AI provider is unavailable")
        if status.get("status") == "LOGIN_REQUIRED":
            raise ProviderLoginRequired("AI provider login is required")
        if status.get("status") != "READY":
            raise ProviderUnavailable("AI provider is unavailable")
        return provider


def _prompt(role: str, payload: dict[str, object]) -> str:
    contract = (
        "당신은 네이버 Place PREVIEW_ONLY 워크플로의 도구 없는 "
        f"{role} 역할입니다. 입력 JSON에 있는 한 매장의 근거만 사용하세요. "
        "가격·할인·행사·인기·후기 원문·효과를 만들지 마세요. "
        "사고과정이나 설명문 없이 제공된 JSON Schema 결과만 반환하세요."
    )
    return contract + "\nINPUT_JSON\n" + json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _identity_bundle(
    identity: dict[str, object], answers: list[dict[str, object]]
) -> tuple[dict[str, object], dict[str, dict[str, str]], list[dict[str, str]]]:
    if type(identity) is not dict:
        raise ValueError("identity is invalid")
    normalized: dict[str, object] = {
        "display_name": _bounded_text("display_name", identity.get("display_name"), 100),
        "category": _bounded_text("category", identity.get("category"), 100),
        "description": _optional_text("description", identity.get("description", ""), 500),
        "address": _optional_text("address", identity.get("address", ""), 300),
        "offerings": _string_list("offerings", identity.get("offerings", []), 20, 100),
        "identity_keywords": _string_list(
            "identity_keywords", identity.get("identity_keywords", []), 5, 50
        ),
        "amenities": _string_list("amenities", identity.get("amenities", []), 20, 100),
        "tone": _optional_text("tone", identity.get("tone", ""), 100),
    }
    claims = identity.get("source_claims")
    if type(claims) is not list or not 1 <= len(claims) <= 50:
        raise ValueError("source claims are invalid")
    evidence: dict[str, dict[str, str]] = {}
    for claim in claims:
        if type(claim) is not dict:
            raise ValueError("source claim is invalid")
        claim_id = _bounded_text("claim_id", claim.get("claim_id"), 128)
        field = _bounded_text("field", claim.get("field"), 30)
        text = _bounded_text("claim text", claim.get("text"), 500)
        if claim_id in evidence:
            raise ValueError("source claim is duplicated")
        evidence[claim_id] = {"evidence_id": claim_id, "field": field, "text": text}
    normalized_answers = _answers(answers)
    for item in normalized_answers:
        digest = hashlib.sha256(
            (item["question_id"] + "\x00" + item["answer"]).encode("utf-8")
        ).hexdigest()
        evidence_id = f"operator-{digest}"
        evidence[evidence_id] = {
            "evidence_id": evidence_id,
            "field": "OPERATOR_ANSWER",
            "text": item["answer"],
        }
    normalized["source_claims"] = list(evidence.values())
    return normalized, evidence, normalized_answers


def _answers(value: object) -> list[dict[str, str]]:
    if type(value) is not list or len(value) > 3:
        raise ValueError("answers are invalid")
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in value:
        if type(item) is not dict or set(item) != {"question_id", "answer"}:
            raise ValueError("answer is invalid")
        question_id = _bounded_text("question_id", item["question_id"], 64)
        answer = _bounded_text("answer", item["answer"], 500)
        if question_id in seen:
            raise ValueError("answer is duplicated")
        seen.add(question_id)
        result.append({"question_id": question_id, "answer": answer})
    return result


def _forbidden_terms(value: object) -> list[str]:
    if type(value) is not list or len(value) > 50:
        raise ValueError("forbidden terms are invalid")
    return [_bounded_text("forbidden term", item, 100) for item in value]


def _assert_claims_grounded(text: str, evidence_texts: list[str]) -> None:
    normalized_evidence = [_normalize(item) for item in evidence_texts]
    for pattern in _CLAIM_PATTERNS:
        for match in pattern.finditer(text):
            claim = _normalize(match.group(0))
            if not any(claim in evidence_text for evidence_text in normalized_evidence):
                raise AiOutputRejected("AI output contains an unverified claim")


def _validate_plan(
    value: object,
    target_months: list[int],
    evidence: dict[str, dict[str, str]],
) -> dict[str, object]:
    allowed_evidence = set(evidence)
    if type(value) is not dict or set(value) != {"status", "questions", "angles"}:
        raise AiOutputRejected("planner output is invalid")
    status = value["status"]
    questions = value["questions"]
    angles = value["angles"]
    if status not in {"READY", "NEEDS_INPUT"} or type(questions) is not list or type(angles) is not list:
        raise AiOutputRejected("planner output is invalid")
    if status == "NEEDS_INPUT":
        if not 1 <= len(questions) <= 3 or angles:
            raise AiOutputRejected("planner questions are invalid")
        normalized_questions: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in questions:
            if type(item) is not dict or set(item) != {"question_id", "question", "reason"}:
                raise AiOutputRejected("planner questions are invalid")
            question_id = _bounded_ai_text("question_id", item["question_id"], 64)
            if question_id in seen:
                raise AiOutputRejected("planner questions are duplicated")
            seen.add(question_id)
            question = _bounded_ai_text("question", item["question"], 200)
            reason = _bounded_ai_text("reason", item["reason"], 200)
            _assert_claims_grounded(question + " " + reason, [])
            normalized_questions.append(
                {
                    "question_id": question_id,
                    "question": question,
                    "reason": reason,
                }
            )
        return {"status": status, "questions": normalized_questions, "angles": []}
    if questions or len(angles) != len(target_months):
        raise AiOutputRejected("planner angles are invalid")
    normalized_angles: list[dict[str, object]] = []
    angle_ids: set[str] = set()
    for expected_month, item in zip(target_months, angles, strict=True):
        if type(item) is not dict or set(item) != {
            "month",
            "angle_id",
            "focus",
            "evidence_ids",
            "avoid",
        }:
            raise AiOutputRejected("planner angles are invalid")
        if item["month"] != expected_month:
            raise AiOutputRejected("planner month is invalid")
        angle_id = _bounded_ai_text("angle_id", item["angle_id"], 64)
        if angle_id in angle_ids:
            raise AiOutputRejected("planner angles are duplicated")
        angle_ids.add(angle_id)
        evidence_ids = _ai_string_list("evidence_ids", item["evidence_ids"], 10, 128)
        if not evidence_ids or any(evidence_id not in allowed_evidence for evidence_id in evidence_ids):
            raise AiOutputRejected("planner evidence is invalid")
        focus = _bounded_ai_text("focus", item["focus"], 300)
        _assert_claims_grounded(focus, [evidence[evidence_id]["text"] for evidence_id in evidence_ids])
        normalized_angles.append(
            {
                "month": expected_month,
                "angle_id": angle_id,
                "focus": focus,
                "evidence_ids": evidence_ids,
                "avoid": _ai_string_list("avoid", item["avoid"], 10, 100),
            }
        )
    return {"status": status, "questions": [], "angles": normalized_angles}


def _validate_materials(
    value: object,
    *,
    target_months: list[int],
    evidence: dict[str, dict[str, str]],
    display_name: object,
    forbidden_terms: list[str],
) -> list[dict[str, object]]:
    if type(value) is not dict or set(value) != {"materials"} or type(value["materials"]) is not list:
        raise AiOutputRejected("writer output is invalid")
    raw_materials = value["materials"]
    if len(raw_materials) != len(target_months):
        raise AiOutputRejected("writer material count is invalid")
    name = _bounded_text("display_name", display_name, 100)
    normalized: list[dict[str, object]] = []
    seen_titles: set[str] = set()
    seen_bodies: set[str] = set()
    blocked = tuple(_normalize(item) for item in (*_BLOCKED_COPY, *forbidden_terms))
    for expected_month, item in zip(target_months, raw_materials, strict=True):
        if type(item) is not dict or set(item) != {"month", "title", "body", "evidence_ids"}:
            raise AiOutputRejected("writer material is invalid")
        if item["month"] != expected_month:
            raise AiOutputRejected("writer month is invalid")
        title = _bounded_ai_text("title", item["title"], 40, minimum=5)
        body = _bounded_ai_text("body", item["body"], 1000, minimum=20)
        evidence_ids = _ai_string_list("evidence_ids", item["evidence_ids"], 10, 128)
        if not evidence_ids or any(evidence_id not in evidence for evidence_id in evidence_ids):
            raise AiOutputRejected("writer evidence is invalid")
        combined = title + " " + body
        if name not in combined:
            raise AiOutputRejected("writer store anchor is missing")
        used_anchor_texts = [
            evidence[evidence_id]["text"]
            for evidence_id in evidence_ids
            if evidence[evidence_id]["text"] != name
        ]
        _assert_claims_grounded(combined, [evidence[evidence_id]["text"] for evidence_id in evidence_ids])
        normalized_combined = _normalize(combined)
        has_grounded_anchor = any(
            _normalize(anchor) in normalized_combined
            or any(
                _normalize(token) in normalized_combined
                for token in _ANCHOR_TOKEN_PATTERN.findall(anchor)
                if token not in _GENERIC_ANCHOR_TOKENS
            )
            for anchor in used_anchor_texts
        )
        if not used_anchor_texts or not has_grounded_anchor:
            raise AiOutputRejected("writer evidence anchor is missing")
        if any(term and term in normalized_combined for term in blocked):
            raise AiOutputRejected("writer output contains a forbidden term")
        normalized_title = _normalize(title)
        normalized_body = _normalize(body)
        if normalized_title in seen_titles or normalized_body in seen_bodies:
            raise AiOutputRejected("writer output is duplicated")
        seen_titles.add(normalized_title)
        seen_bodies.add(normalized_body)
        normalized.append(
            {
                "month": expected_month,
                "month_label": f"{expected_month}월",
                "title": title,
                "body": body,
                "evidence_ids": evidence_ids,
            }
        )
    return normalized


def _input_hash(value: dict[str, object]) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(b"naver-place-news:subscription-ai-input:v1\x00" + encoded).hexdigest()


def _bounded_text(name: str, value: object, maximum: int) -> str:
    if type(value) is not str:
        raise ValueError(f"{name} is invalid")
    normalized = " ".join(value.split())
    if not normalized or len(normalized) > maximum:
        raise ValueError(f"{name} is invalid")
    return normalized


def _optional_text(name: str, value: object, maximum: int) -> str:
    if type(value) is not str:
        raise ValueError(f"{name} is invalid")
    normalized = " ".join(value.split())
    if len(normalized) > maximum:
        raise ValueError(f"{name} is invalid")
    return normalized


def _string_list(name: str, value: object, maximum_items: int, maximum_chars: int) -> list[str]:
    if type(value) is not list or len(value) > maximum_items:
        raise ValueError(f"{name} is invalid")
    return [_bounded_text(name, item, maximum_chars) for item in value]


def _bounded_ai_text(name: str, value: object, maximum: int, *, minimum: int = 1) -> str:
    try:
        result = _bounded_text(name, value, maximum)
    except ValueError as exc:
        raise AiOutputRejected(f"AI {name} is invalid") from exc
    if len(result) < minimum:
        raise AiOutputRejected(f"AI {name} is invalid")
    return result


def _ai_string_list(name: str, value: object, maximum_items: int, maximum_chars: int) -> list[str]:
    try:
        return _string_list(name, value, maximum_items, maximum_chars)
    except ValueError as exc:
        raise AiOutputRejected(f"AI {name} is invalid") from exc


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())
