from __future__ import annotations

import argparse
import json
import sys
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen


_EXPECTED_RESEARCH_SOURCE = "REGISTERED_HAR_API_TEMPLATE"


def _contains_dom_id(html: str, dom_id: str) -> bool:
    return f'id="{dom_id}"' in html or f"id='{dom_id}'" in html


def evaluate_contract(contract: dict[str, Any], health: dict[str, Any], html: str) -> dict[str, Any]:
    failures: list[str] = []
    for dom_id in contract.get("required_dom_ids", []):
        if type(dom_id) is str and not _contains_dom_id(html, dom_id):
            failures.append(f"required DOM id missing: {dom_id}")
    for dom_id in contract.get("forbidden_dom_ids", []):
        if type(dom_id) is str and _contains_dom_id(html, dom_id):
            failures.append(f"forbidden DOM id present: {dom_id}")
    if contract.get("research_request_keys") != ["url"]:
        failures.append(f"research_request_keys mismatch: {contract.get('research_request_keys')}")
    response_keys = contract.get("research_response_keys")
    if type(response_keys) is not list or "marketing_brief" not in response_keys:
        failures.append("research_response_keys missing marketing_brief")
    if contract.get("runtime_har_upload_required") is not False:
        failures.append("contract runtime_har_upload_required must be false")
    if health.get("research_data_source") != _EXPECTED_RESEARCH_SOURCE:
        failures.append(f"health research_data_source mismatch: {health.get('research_data_source')}")
    if health.get("runtime_har_upload_required") is not False:
        failures.append("health runtime_har_upload_required must be false")
    return {"ok": not failures, "failures": failures}


def _get_json(base_url: str, path: str) -> dict[str, Any]:
    request = Request(base_url.rstrip("/") + path, headers={"Accept": "application/json"})
    with urlopen(request, timeout=5) as response:
        raw = response.read()
    parsed = json.loads(raw.decode("utf-8"))
    if type(parsed) is not dict:
        raise ValueError(f"{path} returned non-object JSON")
    return parsed


def _get_text(base_url: str, path: str) -> str:
    request = Request(base_url.rstrip("/") + path, headers={"Accept": "text/html"})
    with urlopen(request, timeout=5) as response:
        raw = response.read()
    return raw.decode("utf-8", "replace")


def check_live(base_url: str) -> dict[str, Any]:
    health = _get_json(base_url, "/health")
    contract = _get_json(base_url, "/api/contract")
    html = _get_text(base_url, "/")
    result = evaluate_contract(contract, health, html)
    return result | {"base_url": base_url, "health": health, "contract": contract}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="로컬 새소식 UI 프론트/백엔드 계약 점검")
    parser.add_argument("--url", "--base-url", dest="url", default="http://127.0.0.1:8766")
    args = parser.parse_args(argv)
    try:
        result = check_live(args.url)
    except (OSError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
        print(f"FAIL: 로컬 UI 계약을 확인하지 못했습니다: {exc}")
        return 2
    if result["ok"]:
        print("PASS: 프론트엔드와 백엔드 계약이 맞습니다.")
        print(f"- URL: {result['base_url']}")
        print(f"- research_data_source: {result['health'].get('research_data_source')}")
        print("- runtime_har_upload_required: false")
        return 0
    print("FAIL: 프론트엔드와 백엔드 계약이 맞지 않습니다.")
    for failure in result["failures"]:
        print(f"- {failure}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
