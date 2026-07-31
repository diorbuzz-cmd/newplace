from __future__ import annotations

import argparse
import json
from pathlib import Path

from naver_place_news.subscription_ai import ClaudeCliProvider, CodexCliProvider


SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["READY"]},
        "summary": {"type": "string", "minLength": 1, "maxLength": 80},
    },
    "required": ["status", "summary"],
    "additionalProperties": False,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="실제 개인 구독 adapter structured-output smoke")
    parser.add_argument("--provider", choices=("codex", "claude"), required=True)
    parser.add_argument(
        "--confirm-subscription-use",
        action="store_true",
        help="실제 구독 provider 호출 1회를 명시적으로 허용합니다.",
    )
    args = parser.parse_args()
    if not args.confirm_subscription_use:
        parser.error("--confirm-subscription-use is required")

    scratch = Path("var/ai-runtime-smoke")
    providers = {
        "codex": CodexCliProvider(scratch_root=scratch, timeout_seconds=120),
        "claude": ClaudeCliProvider(scratch_root=scratch, timeout_seconds=120),
    }
    provider = providers[args.provider]
    status = provider.status()["status"]
    if status != "READY":
        raise RuntimeError(f"selected provider is not ready: {status}")
    result = provider.generate(
        role="SMOKE_TEST",
        prompt="도구를 사용하지 말고 다음 JSON만 반환하세요: status는 READY, summary는 '구독 AI 연결 확인'입니다.",
        schema=SCHEMA,
    )
    print(
        json.dumps(
            {
                "provider": result.provider,
                "status": status,
                "output": result.output,
                "credential_capture": False,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
