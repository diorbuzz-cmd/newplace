from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.resources import as_file, files
from pathlib import Path
from typing import Callable, cast
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .store_research import (
    InvalidPublicPlaceUrl,
    canonical_public_place_url,
    claim_id_for,
    extract_public_place_id,
    validate_public_place_url,
)

RUNTIME_CONTRACT_VERSION = "REGISTERED_PLACE_API_RUNTIME_V1"
PUBLIC_PLACE_ID_PLACEHOLDER = "$PUBLIC_PLACE_ID"
_PACKAGED_REGISTRY = ("resources", "registered-public-place-api-template.json")
_ALLOWED_ENDPOINTS = frozenset(
    {
        "https://pcmap-api.place.naver.com/graphql",
        "https://bff-gateway.place.naver.com/graphql",
    }
)
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_MAX_STRING_CHARS = 500
_MAX_LIST_ITEMS = 20
_TRANSIENT_HTTP_STATUS = frozenset({405, 408, 429, 500, 502, 503, 504})


class RegisteredPlaceApiRuntimeError(RuntimeError):
    pass


class RegisteredPlaceApiRuntimeNotConfigured(RegisteredPlaceApiRuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RuntimeRequest:
    method: str
    url: str
    body: bytes
    headers: dict[str, str]
    timeout_seconds: float


RuntimeTransport = Callable[[RuntimeRequest], object]


@dataclass(frozen=True, slots=True)
class _RuntimeTemplate:
    template_id: str
    method: str
    endpoint: str
    headers: dict[str, str]
    request_template: dict[str, object]
    field_paths: dict[str, object]


def _bounded_text(value: object, limit: int = _MAX_STRING_CHARS) -> str:
    if type(value) is not str:
        return ""
    text = " ".join(value.split())
    return text[:limit]


def _dedupe(items: list[str], limit: int = _MAX_LIST_ITEMS) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = _bounded_text(item, 100)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _validate_endpoint(endpoint: object) -> str:
    if type(endpoint) is not str or endpoint not in _ALLOWED_ENDPOINTS:
        raise RegisteredPlaceApiRuntimeError("runtime endpoint is not allowlisted")
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment:
        raise RegisteredPlaceApiRuntimeError("runtime endpoint is invalid")
    return endpoint


def _validate_template_headers(headers: object) -> dict[str, str]:
    if headers is None:
        return {}
    if type(headers) is not dict:
        raise RegisteredPlaceApiRuntimeError("runtime template headers are invalid")
    allowed = {"origin", "referer", "accept-language"}
    forbidden = {"cookie", "authorization", "x-naver-token", "x-csrf-token"}
    safe: dict[str, str] = {}
    for name, value in headers.items():
        if type(name) is not str or type(value) is not str:
            raise RegisteredPlaceApiRuntimeError("runtime template headers must be strings")
        normalized = name.casefold()
        if normalized in forbidden or normalized not in allowed:
            raise RegisteredPlaceApiRuntimeError("runtime template header is not allowlisted")
        if any(ord(character) <= 32 or ord(character) == 127 for character in name + value):
            raise RegisteredPlaceApiRuntimeError("runtime template header contains control characters")
        safe[name] = value
    return safe


def _replace_placeholder(value: object, public_place_id: str) -> object:
    if type(value) is str:
        return value.replace(PUBLIC_PLACE_ID_PLACEHOLDER, public_place_id)
    if type(value) is list:
        return [_replace_placeholder(item, public_place_id) for item in value]
    if type(value) is dict:
        return {key: _replace_placeholder(item, public_place_id) for key, item in value.items() if type(key) is str}
    if value is None or type(value) in {bool, int, float}:
        return value
    raise RegisteredPlaceApiRuntimeError("runtime request template contains unsupported values")


def _path_segments(path: object) -> list[str]:
    if type(path) is not list or not path or any(type(item) is not str or item == "" for item in path):
        raise RegisteredPlaceApiRuntimeError("runtime field path is invalid")
    return path


def _extract_path_values(value: object, path: object) -> list[object]:
    segments = _path_segments(path)

    def walk(current: object, remaining: list[str]) -> list[object]:
        if not remaining:
            return [current]
        head, tail = remaining[0], remaining[1:]
        if head == "*":
            if type(current) is not list:
                return []
            found: list[object] = []
            for item in current:
                found.extend(walk(item, tail))
            return found
        if type(current) is not dict or head not in current:
            return []
        return walk(current[head], tail)

    return walk(value, segments)


def _first_text(response: object, paths: dict[str, object], key: str) -> str:
    path = paths.get(key)
    if path is None:
        return ""
    for value in _extract_path_values(response, path):
        text = _bounded_text(value)
        if text:
            return text
    return ""


def _text_list(response: object, paths: dict[str, object], key: str) -> list[str]:
    path = paths.get(key)
    if path is None:
        return []
    return _dedupe([_bounded_text(value, 100) for value in _extract_path_values(response, path)])


def _keyword_reviews(response: object, paths: dict[str, object]) -> list[dict[str, object]]:
    spec = paths.get("keyword_reviews")
    if type(spec) is not dict:
        return []
    item_path = spec.get("items")
    keyword_path = spec.get("keyword")
    count_path = spec.get("count")
    if item_path is None or keyword_path is None or count_path is None:
        return []
    reviews: list[dict[str, object]] = []
    for item in _extract_path_values(response, item_path):
        keyword = ""
        for value in _extract_path_values(item, keyword_path):
            keyword = _bounded_text(value, 100)
            if keyword:
                break
        count = None
        for value in _extract_path_values(item, count_path):
            if type(value) is int and value >= 0:
                count = value
                break
            if type(value) is str and value.isdigit():
                count = int(value)
                break
        if keyword and count is not None:
            reviews.append({"keyword": keyword, "count": count})
        if len(reviews) >= _MAX_LIST_ITEMS:
            break
    return reviews


def _json_transport(request: RuntimeRequest) -> object:
    urllib_request = Request(
        request.url,
        data=request.body,
        headers=request.headers,
        method=request.method,
    )
    with urlopen(urllib_request, timeout=request.timeout_seconds) as response:  # nosec: allowlisted by _validate_endpoint
        raw = response.read(_MAX_RESPONSE_BYTES + 1)
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise RegisteredPlaceApiRuntimeError("runtime response is too large")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegisteredPlaceApiRuntimeError("runtime response is not JSON") from exc


class RegisteredPlaceApiRuntimeClient:
    def __init__(
        self,
        templates: tuple[_RuntimeTemplate, ...],
        *,
        transport: RuntimeTransport | None = None,
        timeout_seconds: float = 5.0,
    ):
        if not templates:
            raise RegisteredPlaceApiRuntimeNotConfigured("no active runtime templates are registered")
        self.templates = templates
        self.transport = transport or _json_transport
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_dict(
        cls,
        registry: dict[str, object],
        *,
        transport: RuntimeTransport | None = None,
        timeout_seconds: float = 5.0,
    ) -> "RegisteredPlaceApiRuntimeClient":
        if type(registry) is not dict or registry.get("contract_version") != RUNTIME_CONTRACT_VERSION:
            raise RegisteredPlaceApiRuntimeError("runtime registry contract is invalid")
        raw_templates = registry.get("templates")
        if type(raw_templates) is not list:
            raise RegisteredPlaceApiRuntimeError("runtime registry templates are invalid")
        templates: list[_RuntimeTemplate] = []
        for raw in raw_templates:
            if type(raw) is not dict or raw.get("status") != "ACTIVE":
                continue
            template_id = _bounded_text(raw.get("template_id"), 120)
            method = _bounded_text(raw.get("method"), 10).upper()
            endpoint = _validate_endpoint(raw.get("endpoint"))
            request_template = raw.get("request_template")
            field_paths = raw.get("field_paths")
            if not template_id or method != "POST" or type(request_template) is not dict or type(field_paths) is not dict:
                raise RegisteredPlaceApiRuntimeError("runtime template is invalid")
            templates.append(
                _RuntimeTemplate(
                    template_id=template_id,
                    method=method,
                    endpoint=endpoint,
                    headers=_validate_template_headers(raw.get("headers")),
                    request_template=request_template,
                    field_paths=field_paths,
                )
            )
        return cls(tuple(templates), transport=transport, timeout_seconds=timeout_seconds)

    @classmethod
    def from_file(
        cls,
        path: str | Path,
        *,
        transport: RuntimeTransport | None = None,
        timeout_seconds: float = 5.0,
    ) -> "RegisteredPlaceApiRuntimeClient":
        registry_path = Path(path)
        try:
            parsed = json.loads(registry_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise RegisteredPlaceApiRuntimeNotConfigured("runtime registry file is missing") from exc
        except json.JSONDecodeError as exc:
            raise RegisteredPlaceApiRuntimeError("runtime registry file is not valid JSON") from exc
        return cls.from_dict(parsed, transport=transport, timeout_seconds=timeout_seconds)

    def research(self, url: str) -> dict[str, object]:
        safe_url = validate_public_place_url(url)
        public_place_id = extract_public_place_id(safe_url)
        if public_place_id is None:
            raise InvalidPublicPlaceUrl("public Place ID is required")
        canonical_url = canonical_public_place_url(safe_url)
        display_name = ""
        category = ""
        description = ""
        address = ""
        offerings: list[str] = []
        keyword_reviews: list[dict[str, object]] = []
        amenities: list[str] = []
        ai_briefing = ""
        template_errors: list[RegisteredPlaceApiRuntimeError] = []
        for template in self.templates:
            try:
                response = self._call_template(template, public_place_id)
            except RegisteredPlaceApiRuntimeError as exc:
                template_errors.append(exc)
                continue
            paths = template.field_paths
            response_place_id = _first_text(response, paths, "response_place_id")
            if response_place_id and response_place_id != public_place_id:
                raise RegisteredPlaceApiRuntimeError("runtime response Place ID does not match request")
            display_name = display_name or _first_text(response, paths, "display_name")
            category = category or _first_text(response, paths, "category")
            description = description or _first_text(response, paths, "description")
            address = address or _first_text(response, paths, "address")
            offerings.extend(_text_list(response, paths, "offerings"))
            keyword_reviews.extend(_keyword_reviews(response, paths))
            amenities.extend(_text_list(response, paths, "amenities"))
            ai_briefing = ai_briefing or _first_text(response, paths, "ai_briefing")
        offerings = _dedupe(offerings)
        amenities = _dedupe(amenities)
        keyword_reviews = keyword_reviews[:_MAX_LIST_ITEMS]
        if not any((display_name, category, description, address, offerings, keyword_reviews, amenities, ai_briefing)) and template_errors:
            raise RegisteredPlaceApiRuntimeError("all runtime templates failed") from template_errors[-1]
        claims = self._source_claims(canonical_url, display_name, category, description, address, offerings)
        return {
            "public_place_id": public_place_id,
            "canonical_url": canonical_url,
            "observed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "display_name": display_name,
            "category": category,
            "description": description,
            "address": address,
            "offerings": offerings,
            "source_claims": claims,
            "identity_keywords": _dedupe([category, *offerings], 5),
            "keyword_reviews": keyword_reviews,
            "amenities": amenities,
            "ai_briefing": ai_briefing,
            "tone": "담백하고 친근하게",
            "status": "NEEDS_CONFIRMATION" if display_name and category else "INSUFFICIENT_PUBLIC_DATA",
        }

    def _call_template(self, template: _RuntimeTemplate, public_place_id: str) -> object:
        body_object = _replace_placeholder(template.request_template, public_place_id)
        body = json.dumps(body_object, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36",
        }
        headers.update(
            {
                name: cast(str, _replace_placeholder(value, public_place_id))
                for name, value in template.headers.items()
            }
        )
        request = RuntimeRequest(
            method=template.method,
            url=template.endpoint,
            body=body,
            headers=headers,
            timeout_seconds=self.timeout_seconds,
        )
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                return self.transport(request)
            except HTTPError as exc:
                last_error = exc
                if exc.code not in _TRANSIENT_HTTP_STATUS or attempt == 2:
                    break
                time.sleep(0.2 * (attempt + 1))
            except URLError as exc:
                last_error = exc
                if attempt == 2:
                    break
                time.sleep(0.2 * (attempt + 1))
        raise RegisteredPlaceApiRuntimeError("runtime template request failed") from last_error

    @staticmethod
    def _source_claims(
        canonical_url: str,
        display_name: str,
        category: str,
        description: str,
        address: str,
        offerings: list[str],
    ) -> list[dict[str, str]]:
        values: list[tuple[str, str]] = []
        for field, text in (
            ("NAME", display_name),
            ("CATEGORY", category),
            ("DESCRIPTION", description),
            ("ADDRESS", address),
        ):
            if text:
                values.append((field, text))
        values.extend(("OFFERING", item) for item in offerings)
        return [
            {
                "claim_id": claim_id_for(field, text, canonical_url, "PUBLIC_PAGE"),
                "field": field,
                "text": text,
                "source_url": canonical_url,
                "evidence_type": "PUBLIC_PAGE",
            }
            for field, text in values
        ]


def load_default_registered_runtime(path: str | Path | None = None) -> RegisteredPlaceApiRuntimeClient | None:
    try:
        if path is not None:
            return RegisteredPlaceApiRuntimeClient.from_file(path)
        resource = files("naver_place_news").joinpath(*_PACKAGED_REGISTRY)
        with as_file(resource) as resource_path:
            return RegisteredPlaceApiRuntimeClient.from_file(resource_path)
    except RegisteredPlaceApiRuntimeNotConfigured:
        return None
