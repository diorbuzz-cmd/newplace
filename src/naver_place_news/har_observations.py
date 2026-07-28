from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, unquote, unquote_plus, urlsplit


ANALYSIS_VERSION = 2
_MAX_HAR_BYTES = 256 * 1024 * 1024
_MAX_ENTRIES = 10_000
_MAX_JSON_TEXT_CHARS = 20_000_000
_MAX_URL_CHARS = 65_536
_MAX_QUERY_FIELDS = 1_024
_MAX_QUERY_COMPONENT_CHARS = 4_096
_MAX_PATH_SEGMENTS = 256
_MAX_FORM_PARAMS = 1_024
_MAX_METADATA_NAME_CHARS = 256
_MAX_OUTPUT_BYTES = 16 * 1024 * 1024
_MAX_SHAPE_DEPTH = 6
_MAX_SHAPE_KEYS = 64
_MAX_WALK_DEPTH = 12
_MAX_WALK_NODES = 10_000

_SECRET_KEYS = {
    "accesstoken",
    "apikey",
    "authorization",
    "clientsecret",
    "cookie",
    "cookies",
    "credential",
    "credentials",
    "csrftoken",
    "idtoken",
    "jwt",
    "password",
    "passwd",
    "refreshtoken",
    "secret",
    "session",
    "sessionid",
    "token",
    "xaccesstoken",
}
_SENSITIVE_NAME_FRAGMENTS = (
    "authorization",
    "credential",
    "password",
    "secret",
    "session",
    "token",
    "cookie",
    "jwt",
)
_AUTH_PATH_WORDS = {
    "auth",
    "authentication",
    "authorize",
    "captcha",
    "login",
    "logout",
    "oauth",
    "oauth2",
    "password",
    "refresh",
    "session",
    "sessions",
    "signin",
    "signout",
    "token",
}
_AUTH_PATH_PREFIXES = (
    "auth",
    "authenticate",
    "authentication",
    "authorization",
    "authorize",
    "captcha",
    "login",
    "logout",
    "oauth",
    "refresh",
    "session",
    "signin",
    "signout",
    "sso",
    "token",
)
_AUTH_QUERY_KEYS = frozenset(
    (
        "apikey",
        "clientid",
        "clientsecret",
        "code",
        "hmac",
        "key",
        "nonce",
        "sig",
        "signature",
        "sso",
        "state",
        "ticket",
    )
)
_AUTH_OPERATION_FRAGMENTS = (
    "auth",
    "authentication",
    "authorization",
    "authorize",
    "credential",
    "login",
    "logout",
    "oauth",
    "password",
    "refresh",
    "session",
    "signin",
    "signout",
    "sso",
    "token",
)
_AUTH_PATH_FRAGMENTS = (
    "auth", "credential", "login", "logout", "oauth", "session", "signin", "signout", "sso", "token",
)
_SCOPE_KEYS = {
    "bookingbusinessid",
    "businessid",
    "channelid",
    "placeid",
    "placeseq",
    "smartplaceplaceid",
    "storeid",
}
_SAFE_SCHEMA_CANONICAL = {
    "bookingbusinessid": "bookingBusinessId", "businessid": "businessId", "channelid": "channelId",
    "code": "code", "content": "content", "cursor": "cursor", "data": "data",
    "description": "description", "error": "error", "feed": "feed", "feeds": "feeds",
    "feedseq": "feedSeq", "feedtype": "feedType", "ispinned": "isPinned",
    "isscheduled": "isScheduled", "items": "items", "media": "media", "message": "message",
    "name": "name", "operationname": "operationName", "page": "page",
    "pinnedenddatetime": "pinnedEndDateTime", "pinnedstartdatetime": "pinnedStartDateTime",
    "place": "place", "placeid": "placeId", "placenews": "placeNews",
    "otherplacenews": "otherPlaceNews", "placeseq": "placeSeq", "query": "query",
    "result": "result", "smartplaceplaceid": "smartplacePlaceId", "status": "status",
    "storeid": "storeId", "title": "title", "variables": "variables", "value": "value",
}
_SAFE_SCHEMA_FIELDS = set(_SAFE_SCHEMA_CANONICAL)
_SAFE_ROUTE_SEGMENTS = {
    "api", "business", "content", "create", "detail", "draft", "editor", "feed", "feeds",
    "graphql", "image", "list", "media", "news", "p", "place", "places", "publish",
    "schedule", "selector", "smartplace", "store", "update", "upload", "v1", "v2", "video",
}
_PATH_SCOPE_SEGMENTS = {"business", "place", "store"}
_SAFE_QUERY_CANONICAL = {
    "cursor": "cursor", "page": "page", "placeid": "placeId", "placeseq": "placeSeq",
    "storeid": "storeId", "tracking": "tracking",
}
_SAFE_QUERY_KEYS = set(_SAFE_QUERY_CANONICAL)
_SAFE_OPERATION_CANONICAL = {"placenews": "PlaceNews", "otherplacenews": "OtherPlaceNews"}
_SAFE_MIME_TYPES = {
    "application/graphql+json", "application/json", "application/x-www-form-urlencoded",
    "multipart/form-data", "text/plain",
}
_PUBLIC_HOSTS = {"new.smartplace.naver.com"}
_SAFE_METHODS = {"DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"}
_SAFE_FIELD_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

_SAFE_FILENAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.json$")
_WINDOWS_RESERVED_NAMES = {
    "aux", "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8", "com9",
    "con", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
    "nul", "prn",
}
_HEX_64_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_UNPARSED_BODY = object()


class HarAnalysisError(ValueError):
    pass


class UnsafeInputLocation(HarAnalysisError):
    pass


class UnsafeOutputLocation(HarAnalysisError):
    pass


class CliArgumentError(ValueError):
    pass


@dataclass
class _WalkBudget:
    nodes: int = 0

    def touch(self, depth: int) -> None:
        self.nodes += 1
        if depth > _MAX_WALK_DEPTH or self.nodes > _MAX_WALK_NODES:
            raise HarAnalysisError("HAR structure exceeds traversal limits")


@dataclass
class _AnalysisContext:
    field_labels: dict[str, str] = field(default_factory=dict)
    host_labels: dict[str, str] = field(default_factory=dict)
    operation_labels: dict[str, str] = field(default_factory=dict)
    query_labels: dict[str, str] = field(default_factory=dict)
    scope_labels: dict[tuple[str, str], str] = field(default_factory=dict)
    endpoint_labels: dict[tuple[str, str, str], str] = field(default_factory=dict)

    def clone(self) -> "_AnalysisContext":
        return _AnalysisContext(
            field_labels=dict(self.field_labels),
            host_labels=dict(self.host_labels),
            operation_labels=dict(self.operation_labels),
            query_labels=dict(self.query_labels),
            scope_labels=dict(self.scope_labels),
            endpoint_labels=dict(self.endpoint_labels),
        )

    def safe_field(self, raw: object) -> str:
        value = str(raw)
        normalized = _normalized_key(value)
        if normalized in _SAFE_SCHEMA_FIELDS and _SAFE_FIELD_PATTERN.fullmatch(value):
            return _SAFE_SCHEMA_CANONICAL[normalized]
        if value not in self.field_labels:
            self.field_labels[value] = f"_field_{len(self.field_labels) + 1:04d}"
        return self.field_labels[value]

    def safe_query_key(self, raw: str) -> str:
        normalized = _normalized_key(raw)
        if normalized in _SAFE_QUERY_KEYS and _SAFE_FIELD_PATTERN.fullmatch(raw):
            return _SAFE_QUERY_CANONICAL[normalized]
        if raw not in self.query_labels:
            self.query_labels[raw] = f"_query_{len(self.query_labels) + 1:04d}"
        return self.query_labels[raw]

    def safe_operation_name(self, raw: str) -> str:
        normalized = _normalized_key(raw)
        if normalized in _SAFE_OPERATION_CANONICAL and _SAFE_FIELD_PATTERN.fullmatch(raw):
            return _SAFE_OPERATION_CANONICAL[normalized]
        if raw not in self.operation_labels:
            self.operation_labels[raw] = f"_operation_{len(self.operation_labels) + 1:04d}"
        return self.operation_labels[raw]

    def safe_host(self, raw: str) -> str:
        if raw in _PUBLIC_HOSTS:
            return raw
        if raw not in self.host_labels:
            self.host_labels[raw] = f"host-{len(self.host_labels) + 1:04d}"
        return self.host_labels[raw]

    def field_scope(self, source: str, field_name: str) -> dict[str, str]:
        key = (f"{source}:field", _normalized_key(field_name))
        if key not in self.scope_labels:
            self.scope_labels[key] = f"scope-{len(self.scope_labels) + 1:04d}"
        return {"source": source, "field": self.safe_field(field_name), "label": self.scope_labels[key]}

    def endpoint(self, host: str, method: str, path_template: str) -> str:
        key = (host, method, path_template)
        if key not in self.endpoint_labels:
            self.endpoint_labels[key] = f"endpoint-{len(self.endpoint_labels) + 1:04d}"
        return self.endpoint_labels[key]


def _normalized_key(value: object) -> str:
    return "".join(character for character in str(value).casefold() if character.isalnum())


def _type_name(value: object) -> str:
    if value is None:
        return "null"
    if type(value) is bool:
        return "bool"
    if type(value) is int:
        return "int"
    if type(value) is float:
        return "float"
    if type(value) is str:
        return "str"
    if type(value) is list:
        return "list"
    if type(value) is dict:
        return "dict"
    return type(value).__name__


def _is_sensitive_name(value: object) -> bool:
    normalized = _normalized_key(value)
    return normalized in _SECRET_KEYS or any(fragment in normalized for fragment in _SENSITIVE_NAME_FRAGMENTS)


def _shape(
    value: object,
    context: _AnalysisContext,
    *,
    depth: int = 0,
    budget: _WalkBudget | None = None,
) -> object:
    budget = budget or _WalkBudget()
    budget.touch(depth)
    if depth > _MAX_SHAPE_DEPTH:
        raise HarAnalysisError("HAR shape exceeds the depth limit")
    if type(value) is dict:
        if len(value) > _MAX_SHAPE_KEYS:
            raise HarAnalysisError("HAR shape exceeds the key limit")
        result: dict[str, object] = {}
        redacted_fields = 0
        for raw_key, child in value.items():
            if _is_sensitive_name(raw_key):
                redacted_fields += 1
                continue
            key = context.safe_field(raw_key)
            result[key] = _shape(child, context, depth=depth + 1, budget=budget)
        if redacted_fields:
            result["_redacted_fields"] = True
        return result
    if type(value) is list:
        return {"item": "unknown"}
    return _type_name(value)


def _mime_essence(value: object) -> str:
    if type(value) is not str:
        return ""
    essence = value.split(";", 1)[0].strip().casefold()
    return essence if essence in _SAFE_MIME_TYPES else ""


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def _strict_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("non-finite JSON number")
    return parsed


def _reject_duplicate_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _parse_json_text(value: object) -> object:
    if type(value) is not str or len(value) > _MAX_JSON_TEXT_CHARS:
        return _UNPARSED_BODY
    try:
        return json.loads(
            value,
            parse_constant=_reject_json_constant,
            parse_float=_strict_json_float,
        )
    except (json.JSONDecodeError, RecursionError, ValueError):
        return _UNPARSED_BODY


def _contains_sensitive_field(
    value: object,
    *,
    depth: int = 0,
    budget: _WalkBudget | None = None,
) -> bool:
    budget = budget or _WalkBudget()
    budget.touch(depth)
    if type(value) is dict:
        for key, child in value.items():
            if _is_sensitive_name(key) or _contains_sensitive_field(child, depth=depth + 1, budget=budget):
                return True
    elif type(value) is list:
        for item in value:
            if _contains_sensitive_field(item, depth=depth + 1, budget=budget):
                return True
    return False


def _entity_scopes(
    value: object,
    context: _AnalysisContext,
    *,
    source: str,
    depth: int = 0,
    budget: _WalkBudget | None = None,
) -> list[dict[str, str]]:
    found: dict[tuple[str, str, str], dict[str, str]] = {}
    budget = budget or _WalkBudget()

    def visit(current: object, current_depth: int) -> None:
        budget.touch(current_depth)
        if type(current) is dict:
            for raw_key, child in current.items():
                key = str(raw_key)
                normalized = _normalized_key(key)
                if normalized in _SCOPE_KEYS and type(child) in {str, int}:
                    scope = context.field_scope(source, key)
                    found[(scope["source"], scope["field"], scope["label"])] = scope
                else:
                    visit(child, current_depth + 1)
        elif type(current) is list:
            for child in current:
                visit(child, current_depth + 1)

    visit(value, depth)
    return [found[key] for key in sorted(found)]


def _safe_values(value: object) -> dict[str, object]:
    if type(value) is not dict:
        return {}
    found: dict[str, object] = {}
    if value.get("feedType") == "NEW":
        found["feedType"] = "NEW"
    if type(value.get("isPinned")) is bool:
        found["isPinned"] = value["isPinned"]
    if type(value.get("isScheduled")) is bool:
        found["isScheduled"] = value["isScheduled"]
    return found


def _normalize_path(path: str, context: _AnalysisContext) -> tuple[str, list[dict[str, str]]]:
    segments: list[str] = []
    scopes: list[dict[str, str]] = []
    previous_route = ""
    decoded = unquote(path, errors="replace")
    if sum(1 for segment in decoded.split("/") if segment) > _MAX_PATH_SEGMENTS:
        raise HarAnalysisError("HAR request path exceeds the segment limit")
    for raw_segment in decoded.split("/"):
        if not raw_segment:
            continue
        lowered = raw_segment.casefold()
        if previous_route in _PATH_SCOPE_SEGMENTS:
            segments.append("{segment}")
            scopes.append(context.field_scope("path", previous_route))
            previous_route = ""
            continue
        if lowered in _SAFE_ROUTE_SEGMENTS and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", raw_segment):
            segments.append(lowered)
            previous_route = lowered
            continue
        segments.append("{segment}")
        previous_route = ""
    return "/" + "/".join(segments), scopes


def _query_metadata(query: str, context: _AnalysisContext) -> tuple[list[str], int, list[dict[str, str]]]:
    safe_keys: list[str] = []
    redacted = 0
    scopes: list[dict[str, str]] = []
    for component in query.split("&") if query else []:
        if "=" not in component:
            redacted += 1
            continue
        parsed = parse_qsl(component, keep_blank_values=True, strict_parsing=False)
        if len(parsed) != 1:
            redacted += 1
            continue
        key, _raw_value = parsed[0]
        if _is_sensitive_name(key):
            redacted += 1
            continue
        safe_keys.append(context.safe_query_key(key))
        if _normalized_key(key) in _SCOPE_KEYS:
            scopes.append(context.field_scope("query", key))
    unique_scopes = {
        (scope["source"], scope["field"], scope["label"]): scope for scope in scopes
    }
    return sorted(set(safe_keys)), redacted, [unique_scopes[key] for key in sorted(unique_scopes)]


def _request_body(
    request: dict[str, object], context: _AnalysisContext
) -> tuple[str, object | None, object, str]:
    post_data = request.get("postData")
    if type(post_data) is not dict:
        return "", None, "UNAVAILABLE", "UNAVAILABLE"
    mime_type = _mime_essence(post_data.get("mimeType"))
    body_text = post_data.get("text")
    if type(body_text) is str and len(body_text) > _MAX_JSON_TEXT_CHARS:
        raise HarAnalysisError("HAR request body exceeds the text limit")
    parsed = _parse_json_text(body_text)
    if parsed is not _UNPARSED_BODY:
        return mime_type, parsed, _shape(parsed, context), "OBSERVED"
    params = post_data.get("params")
    if type(params) is list:
        if len(params) > _MAX_FORM_PARAMS:
            raise HarAnalysisError("HAR form body exceeds the parameter limit")
        shape: dict[str, str] = {}
        redacted = 0
        for item in params:
            if type(item) is not dict or type(item.get("name")) is not str:
                continue
            name = item["name"]
            if len(name) > _MAX_METADATA_NAME_CHARS:
                raise HarAnalysisError("HAR form field name exceeds the length limit")
            if _is_sensitive_name(name):
                redacted += 1
            else:
                shape[context.safe_field(name)] = "str"
        if redacted:
            shape["_redacted_fields"] = True
        return mime_type, None, shape, "OBSERVED"
    return mime_type, None, "UNAVAILABLE", "UNAVAILABLE"


def _response_body(
    response: dict[str, object], context: _AnalysisContext
) -> tuple[str, object | None, object, str]:
    content = response.get("content")
    if type(content) is not dict:
        return "", None, "UNAVAILABLE", "UNAVAILABLE"
    mime_type = _mime_essence(content.get("mimeType"))
    if content.get("encoding") == "base64":
        return mime_type, None, "UNAVAILABLE", "UNAVAILABLE"
    body_text = content.get("text")
    if type(body_text) is str and len(body_text) > _MAX_JSON_TEXT_CHARS:
        raise HarAnalysisError("HAR response body exceeds the text limit")
    parsed = _parse_json_text(body_text)
    if parsed is _UNPARSED_BODY:
        return mime_type, None, "UNAVAILABLE", "UNAVAILABLE"
    return mime_type, parsed, _shape(parsed, context), "OBSERVED"


def _valid_graphql_operation(operation: object) -> bool:
    if type(operation) is not dict:
        return False
    query = operation.get("query")
    has_query = type(query) is str and bool(query.strip())
    extensions = operation.get("extensions")
    if extensions is None:
        return has_query
    if type(extensions) is not dict:
        return False
    if "persistedQuery" not in extensions:
        return has_query
    persisted = extensions.get("persistedQuery")
    return (
        type(persisted) is dict
        and type(persisted.get("version")) is int
        and persisted.get("version") == 1
        and type(persisted.get("sha256Hash")) is str
        and bool(_HEX_64_PATTERN.fullmatch(persisted["sha256Hash"]))
    )


def _graphql_operations(
    request_body: object,
    response_body: object | None,
    context: _AnalysisContext,
) -> list[dict[str, object]]:
    operations = request_body if type(request_body) is list else [request_body]
    if not operations or any(not _valid_graphql_operation(operation) for operation in operations):
        return []
    request_is_batch = type(request_body) is list
    response_is_aligned = (
        type(response_body) is list
        and len(response_body) == len(operations)
        and all(type(item) is dict for item in response_body)
        if request_is_batch
        else type(response_body) is dict
    )
    responses = response_body if type(response_body) is list else [response_body]
    result: list[dict[str, object]] = []
    for index, operation in enumerate(operations):
        operation_name = operation.get("operationName")
        if type(operation_name) is not str or not re.fullmatch(r"[A-Za-z0-9_]{1,128}", operation_name):
            operation_name = "UNKNOWN"
        else:
            operation_name = context.safe_operation_name(operation_name)
        variables = operation.get("variables") if type(operation.get("variables")) is dict else {}
        response_item = responses[index] if response_is_aligned else None
        result.append(
            {
                "request_index": index,
                "response_index": index if response_is_aligned else None,
                "operation_name": operation_name,
                "variables_shape": _shape(variables, context),
                "entity_scopes": _entity_scopes(variables, context, source=f"graphql:{index}"),
                "response_shape": "UNAVAILABLE" if response_item is None else _shape(response_item, context),
            }
        )
    return result


def _is_graphql(path: str, body: object | None) -> bool:
    if "graphql" in path.casefold():
        return True
    operations = body if type(body) is list else [body]
    return bool(operations and all(type(item) is dict and ("operationName" in item or "query" in item) for item in operations))


def _contains_graphql_mutation(body: object | None) -> bool:
    operations = body if type(body) is list else [body]
    for operation in operations:
        if type(operation) is dict and type(operation.get("query")) is str:
            query = re.sub(r"^\s*(?:#[^\n]*\n\s*)*", "", operation["query"])
            if query.startswith("mutation"):
                return True
    return False


def _classify_capability(method: str, path: str, body: object | None, *, graphql: bool) -> str:
    if graphql:
        return "GRAPHQL_OPERATION"
    segments = {segment.casefold() for segment in path.split("/") if segment and not segment.startswith("{")}
    body_keys = {_normalized_key(key) for key in body} if type(body) is dict else set()
    if method == "GET" and segments & {"feed", "feeds", "news"}:
        return "CONTENT_READ_BACK"
    if {"feedtype", "title", "description"}.issubset(body_keys):
        return "CONTENT_SUBMIT"
    if segments & {"media", "upload", "image", "video"}:
        return "MEDIA"
    if "schedule" in segments:
        return "SCHEDULING"
    if segments & {"draft", "editor"}:
        return "CONTENT_EDITOR"
    if method == "GET" and segments & {"business", "place", "store", "selector"}:
        return "ENTITY_SELECTION"
    return "UNKNOWN"


def _classify_safety(method: str, capability: str, request_body: object | None) -> str:
    if _contains_graphql_mutation(request_body) or method in {"PUT", "PATCH", "DELETE"}:
        return "MUTATING"
    if method in {"GET", "HEAD", "OPTIONS"}:
        return "READ_ONLY"
    if method == "POST" and capability in {"CONTENT_SUBMIT", "MEDIA", "SCHEDULING"}:
        return "MUTATING"
    return "AMBIGUOUS"


def _repeated_url_decode(value: str, *, plus: bool = False) -> tuple[str, bool]:
    decoder = unquote_plus if plus else unquote
    current = value
    for _ in range(8):
        decoded = decoder(current, errors="replace")
        if decoded == current:
            return current, True
        current = decoded
    return current, False


def _has_sensitive_query_key(query: str) -> bool:
    for component in query.split("&") if query else []:
        raw_key = component.split("=", 1)[0]
        key, stable = _repeated_url_decode(raw_key, plus=True)
        normalized = _normalized_key(key)
        if not stable or normalized in _AUTH_QUERY_KEYS or _is_sensitive_name(key):
            return True
    return False


def _post_data_has_sensitive_field(request: dict[str, object]) -> bool:
    post_data = request.get("postData")
    if type(post_data) is not dict:
        return False
    params = post_data.get("params")
    if type(params) is list:
        for item in params:
            if type(item) is not dict:
                return True
            name = item.get("name")
            if type(name) is not str:
                return True
            decoded_name, stable = _repeated_url_decode(name)
            normalized = _normalized_key(decoded_name)
            if not stable or normalized in _AUTH_QUERY_KEYS or _is_sensitive_name(decoded_name):
                return True
    mime_type = _mime_essence(post_data.get("mimeType"))
    body_text = post_data.get("text")
    if mime_type == "multipart/form-data":
        return type(body_text) is str or type(params) is not list
    if mime_type != "application/x-www-form-urlencoded" or type(body_text) is not str:
        return False
    components = body_text.split("&") if body_text else []
    if len(components) > _MAX_FORM_PARAMS or any(
        len(component) > _MAX_QUERY_COMPONENT_CHARS for component in components
    ):
        raise HarAnalysisError("HAR form body exceeds the field limit")
    return _has_sensitive_query_key(body_text)


def _graphql_has_sensitive_operation(body: object | None) -> bool:
    operations = body if type(body) is list else [body]
    for operation in operations:
        if type(operation) is not dict:
            continue
        operation_name = _normalized_key(operation.get("operationName"))
        query = operation.get("query")
        query_text = _normalized_key(query) if type(query) is str else ""
        if any(fragment in operation_name or fragment in query_text for fragment in _AUTH_OPERATION_FRAGMENTS):
            return True
    return False


def _is_sensitive_entry(
    request: dict[str, object],
    path: str,
    query: str,
    body: object | None,
    response_body: object | None,
) -> bool:
    decoded_path, stable = _repeated_url_decode(path)
    words = {_normalized_key(part) for part in re.split(r"[\\/]", decoded_path) if part}
    return (
        not stable
        or bool(words & _AUTH_PATH_WORDS)
        or any(word.startswith(prefix) for word in words for prefix in _AUTH_PATH_PREFIXES)
        or any(fragment in word for word in words for fragment in _AUTH_PATH_FRAGMENTS)
        or _has_sensitive_query_key(query)
        or _post_data_has_sensitive_field(request)
        or _contains_sensitive_field(body)
        or _contains_sensitive_field(response_body)
        or _graphql_has_sensitive_operation(body)
    )


def analyze_har(value: object, *, source_sha256: str) -> dict[str, object]:
    if type(source_sha256) is not str or not _HEX_64_PATTERN.fullmatch(source_sha256):
        raise HarAnalysisError("source_sha256 must be a lowercase SHA-256 digest")
    if type(value) is not dict or type(value.get("log")) is not dict:
        raise HarAnalysisError("HAR root must contain a log object")
    entries = value["log"].get("entries")
    if type(entries) is not list or len(entries) > _MAX_ENTRIES:
        raise HarAnalysisError("HAR entries must be a bounded array")

    context = _AnalysisContext()
    observations: list[dict[str, object]] = []
    excluded_sensitive = 0
    for entry_index, entry in enumerate(entries):
        if type(entry) is not dict or type(entry.get("request")) is not dict or type(entry.get("response")) is not dict:
            raise HarAnalysisError("every HAR entry must contain request and response objects")
        request = entry["request"]
        response = entry["response"]
        method = request.get("method")
        url = request.get("url")
        if type(method) is not str or type(url) is not str:
            raise HarAnalysisError("HAR request method and URL must be strings")
        method = method.upper()
        if method not in _SAFE_METHODS:
            raise HarAnalysisError("HAR request method is unsupported")
        if len(url) > _MAX_URL_CHARS:
            raise HarAnalysisError("HAR request URL exceeds the length limit")
        parsed_url = urlsplit(url)
        if (
            parsed_url.scheme.casefold() not in {"http", "https"}
            or not parsed_url.hostname
            or not parsed_url.path.startswith("/")
            or parsed_url.username is not None
            or parsed_url.password is not None
        ):
            raise HarAnalysisError("HAR request URL is invalid")
        try:
            host = parsed_url.hostname.encode("idna").decode("ascii").casefold()
            port = parsed_url.port
        except (UnicodeError, ValueError) as exc:
            raise HarAnalysisError("HAR request URL is invalid") from exc
        if not re.fullmatch(r"[a-z0-9.-]{1,253}", host) or (port is not None and not 1 <= port <= 65535):
            raise HarAnalysisError("HAR request URL is invalid")
        query_field_count = parsed_url.query.count("&") + 1 if parsed_url.query else 0
        if query_field_count > _MAX_QUERY_FIELDS:
            raise HarAnalysisError("HAR request query exceeds the field limit")
        if any(len(component) > _MAX_QUERY_COMPONENT_CHARS for component in parsed_url.query.split("&")):
            raise HarAnalysisError("HAR request query component exceeds the length limit")
        candidate_context = context.clone()
        safe_host = candidate_context.safe_host(host)
        status = response.get("status")
        if type(status) is not int or not 100 <= status <= 599:
            raise HarAnalysisError("HAR response status must be an integer")

        mime_type, body, request_shape, request_body_evidence = _request_body(request, candidate_context)
        response_mime_type, parsed_response, response_shape, response_body_evidence = _response_body(
            response, candidate_context
        )
        if _is_sensitive_entry(request, parsed_url.path, parsed_url.query, body, parsed_response):
            excluded_sensitive += 1
            continue
        context = candidate_context

        path_template, path_scopes = _normalize_path(parsed_url.path, context)
        query_keys, redacted_query_keys, query_scopes = _query_metadata(parsed_url.query, context)
        graphql = _is_graphql(parsed_url.path, body)
        graphql_operations = _graphql_operations(body, parsed_response, context) if graphql else []
        graphql_binding_level = (
            "OBSERVED"
            if graphql_operations and all(operation["response_index"] is not None for operation in graphql_operations)
            else "UNAVAILABLE"
        )
        capability = _classify_capability(method, path_template, body, graphql=bool(graphql_operations))
        body_scopes = [] if graphql else _entity_scopes(body, context, source="body")
        combined_scopes = path_scopes + query_scopes + body_scopes
        unique_scopes = {
            (scope["source"], scope["field"], scope["label"]): scope for scope in combined_scopes
        }
        entity_scopes = [unique_scopes[key] for key in sorted(unique_scopes)]
        safety_class = _classify_safety(method, capability, body)
        if graphql:
            request_shape = "PER_OPERATION" if graphql_operations else "UNAVAILABLE"
            response_shape = "PER_OPERATION" if graphql_binding_level == "OBSERVED" else "UNAVAILABLE"
        observation: dict[str, object] = {
            "entry_index": entry_index,
            "evidence_level": "OBSERVED",
            "host": safe_host,
            "method": method,
            "path_template": path_template,
            "endpoint_label": context.endpoint(safe_host if port is None else f"{safe_host}:{port}", method, path_template),
            "query_keys": query_keys,
            "redacted_query_key_count": redacted_query_keys,
            "capability": capability,
            "capability_evidence_level": "UNAVAILABLE" if capability == "UNKNOWN" else "INFERRED",
            "safety_class": safety_class,
            "safety_evidence_level": "UNAVAILABLE" if safety_class == "AMBIGUOUS" else "INFERRED",
            "entity_scopes": entity_scopes,
            "request": {
                "mime_type": mime_type,
                "shape": request_shape,
                "body_evidence_level": request_body_evidence,
                "safe_values": {} if graphql else _safe_values(body),
            },
            "response": {
                "status": status,
                "mime_type": response_mime_type,
                "shape": response_shape,
                "body_evidence_level": response_body_evidence,
            },
        }
        if graphql:
            observation["graphql_operations"] = graphql_operations
            observation["graphql_binding_level"] = graphql_binding_level
        observations.append(observation)

    source: dict[str, object] = {"sha256": source_sha256, "entry_count": len(entries)}
    return {
        "analysis_version": ANALYSIS_VERSION,
        "source": source,
        "excluded_sensitive_entry_count": excluded_sensitive,
        "observations": observations,
        "coverage": {
            "observed_entry_count": len(observations),
            "capability_interpretation_level": (
                "INFERRED" if any(item["capability"] != "UNKNOWN" for item in observations) else "UNAVAILABLE"
            ),
            "unavailable_by_default": [
                "uncaptured categories",
                "uncaptured media upload",
                "uncaptured scheduling",
                "server-side policy and algorithms",
            ],
        },
    }


def _is_reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _assert_no_link_components(path: Path, error_type: type[HarAnalysisError]) -> None:
    for component in (path, *path.parents):
        if component == Path(component.anchor):
            continue
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
            raise error_type("path contains a symlink or reparse point")


def _component_identities(
    path: Path, error_type: type[HarAnalysisError]
) -> tuple[tuple[str, int, int, int], ...]:
    identities: list[tuple[str, int, int, int]] = []
    for component in reversed((path, *path.parents)):
        if component == Path(component.anchor):
            continue
        try:
            info = component.lstat()
        except FileNotFoundError as exc:
            raise error_type("path component disappeared") from exc
        if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
            raise error_type("path contains a symlink or reparse point")
        identities.append(
            (
                os.path.normcase(os.path.abspath(component)),
                info.st_dev,
                info.st_ino,
                getattr(info, "st_file_attributes", 0),
            )
        )
    return tuple(identities)


def _path_identity_key(path: Path | str) -> str:
    value = str(path)
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif value.startswith("\\\\?\\"):
        value = value[4:]
    return os.path.normcase(os.path.abspath(value))


def _opened_final_path(fd: int, error_type: type[HarAnalysisError]) -> str | None:
    if os.name != "nt":
        return None
    try:
        import ctypes
        import msvcrt

        function = ctypes.windll.kernel32.GetFinalPathNameByHandleW
        function.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
        function.restype = ctypes.c_uint32
        buffer = ctypes.create_unicode_buffer(32_768)
        written = function(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
    except (AttributeError, OSError, ValueError) as exc:
        raise error_type("unable to validate opened file path") from exc
    if written == 0 or written >= len(buffer):
        raise error_type("unable to validate opened file path")
    return buffer.value


def _read_regular_no_follow(
    path: Path,
    *,
    max_bytes: int,
    error_type: type[HarAnalysisError] = UnsafeInputLocation,
) -> bytes:
    expected_path = path.resolve(strict=True)
    parents_before = _component_identities(path.parent, error_type)
    before = path.lstat()
    if stat.S_ISLNK(before.st_mode) or _is_reparse(before):
        raise error_type("symlink or reparse point is forbidden")
    if before.st_nlink != 1:
        raise error_type("hardlinked files are forbidden")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        after = os.fstat(fd)
        if not stat.S_ISREG(after.st_mode) or _is_reparse(after):
            raise error_type("path must be a regular non-reparse file")
        if after.st_nlink != 1:
            raise error_type("hardlinked files are forbidden")
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise error_type("file identity changed while opening")
        opened_path = _opened_final_path(fd, error_type)
        if opened_path is not None and _path_identity_key(opened_path) != _path_identity_key(expected_path):
            raise error_type("opened file escaped the validated path")
        if _component_identities(path.parent, error_type) != parents_before:
            raise error_type("parent identity changed while opening")
        if after.st_size > max_bytes:
            raise error_type("file exceeds the size limit")
        with os.fdopen(fd, "rb", closefd=True) as handle:
            fd = -1
            content = handle.read(max_bytes + 1)
        if len(content) > max_bytes:
            raise error_type("file exceeds the size limit")
        return content
    finally:
        if fd >= 0:
            os.close(fd)


def _external_har_path(project_root: Path, raw: str) -> Path:
    if os.name == "nt" and (raw.startswith("\\") or raw.startswith("//")):
        raise UnsafeInputLocation("network and device namespaces are not allowed")
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    candidate = Path(os.path.abspath(candidate))
    if candidate.suffix.casefold() != ".har":
        raise UnsafeInputLocation("input must be a HAR file")
    _assert_no_link_components(candidate, UnsafeInputLocation)
    resolved = candidate.resolve(strict=True)
    if resolved.suffix.casefold() != ".har" or resolved.is_relative_to(project_root):
        raise UnsafeInputLocation("raw HAR must remain outside the project")
    return candidate


def _approved_project_root() -> Path:
    module_file = Path(os.path.abspath(__file__))
    _assert_no_link_components(module_file, UnsafeOutputLocation)
    module_info = module_file.lstat()
    if not stat.S_ISREG(module_info.st_mode) or module_info.st_nlink != 1:
        raise UnsafeOutputLocation("module path is not a trusted regular file")
    project_root = module_file.resolve(strict=True).parents[2]
    _assert_no_link_components(project_root, UnsafeOutputLocation)
    for marker_name in ("AGENTS.md", "pyproject.toml"):
        marker = project_root / marker_name
        _assert_no_link_components(marker, UnsafeOutputLocation)
        marker_info = marker.lstat()
        if not stat.S_ISREG(marker_info.st_mode) or marker_info.st_nlink != 1:
            raise UnsafeOutputLocation("project marker is not a trusted regular file")
    return project_root


def _private_output_path(project_root: Path, raw: str) -> Path:
    if "\\" in raw or Path(raw).is_absolute() or any(part in {"", ".", ".."} for part in raw.split("/")):
        raise UnsafeOutputLocation("output must be a safe project-relative path")
    parts = raw.split("/")
    if len(parts) != 3 or parts[:2] != ["var", "har-observations"]:
        raise UnsafeOutputLocation("output must be under var/har-observations")
    filename = parts[-1]
    stem = filename.split(".", 1)[0].casefold()
    if (
        not _SAFE_FILENAME_PATTERN.fullmatch(filename)
        or stem in _WINDOWS_RESERVED_NAMES
        or filename.endswith((".", " "))
        or ":" in filename
    ):
        raise UnsafeOutputLocation("output filename is unsafe")
    candidate = project_root.joinpath(*parts)
    current = project_root
    for part in parts[:-1]:
        current = current / part
        if os.path.lexists(current) and (current.is_symlink() or _is_reparse(current.lstat())):
            raise UnsafeOutputLocation("output parent is a symlink or reparse point")
    if os.path.lexists(candidate) and (candidate.is_symlink() or _is_reparse(candidate.lstat())):
        raise UnsafeOutputLocation("output is a symlink or reparse point")
    resolved_parent = candidate.parent.resolve(strict=False)
    if not resolved_parent.is_relative_to(project_root):
        raise UnsafeOutputLocation("output escaped the project")
    return candidate


def _bounded_registry_bytes(value: dict[str, object]) -> bytes:
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    content = bytearray()
    for chunk in encoder.iterencode(value):
        encoded = chunk.encode("utf-8")
        if len(content) + len(encoded) + 1 > _MAX_OUTPUT_BYTES:
            raise UnsafeOutputLocation("registry exceeds the size limit")
        content.extend(encoded)
    content.extend(b"\n")
    return bytes(content)


def _write_private_registry(path: Path, value: dict[str, object]) -> None:
    content = _bounded_registry_bytes(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    _assert_no_link_components(path.parent, UnsafeOutputLocation)
    parent_identity = _component_identities(path.parent, UnsafeOutputLocation)
    if os.path.lexists(path):
        existing = _read_regular_no_follow(path, max_bytes=len(content) + 1, error_type=UnsafeOutputLocation)
        if _component_identities(path.parent, UnsafeOutputLocation) != parent_identity:
            raise UnsafeOutputLocation("output parent identity changed")
        if existing != content:
            raise UnsafeOutputLocation("existing registry differs")
        return
    fd, temp_name = tempfile.mkstemp(prefix=".har-observation-", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
            opened_temp = _opened_final_path(handle.fileno(), UnsafeOutputLocation)
            if opened_temp is not None and _path_identity_key(opened_temp) != _path_identity_key(temp_path):
                raise UnsafeOutputLocation("temporary output escaped the validated path")
        if _component_identities(path.parent, UnsafeOutputLocation) != parent_identity:
            raise UnsafeOutputLocation("output parent identity changed")
        if temp_path.is_symlink() or _is_reparse(temp_path.lstat()):
            raise UnsafeOutputLocation("temporary output is unsafe")
        try:
            os.link(temp_path, path, follow_symlinks=False)
        except FileExistsError:
            existing = _read_regular_no_follow(path, max_bytes=len(content) + 1, error_type=UnsafeOutputLocation)
            if existing != content:
                raise UnsafeOutputLocation("existing registry differs")
        if _component_identities(path.parent, UnsafeOutputLocation) != parent_identity:
            raise UnsafeOutputLocation("output parent identity changed")
    finally:
        try:
            cleanup_safe = _component_identities(path.parent, UnsafeOutputLocation) == parent_identity
        except UnsafeOutputLocation:
            cleanup_safe = False
        if cleanup_safe and os.path.lexists(temp_path):
            temp_path.unlink()
    written = _read_regular_no_follow(path, max_bytes=len(content), error_type=UnsafeOutputLocation)
    if written != content:
        raise UnsafeOutputLocation("registry verification failed")


def sanitize_har_file(input_path: str | Path, output_path: str | Path) -> dict[str, object]:
    project_root = _approved_project_root()
    validated_input = _external_har_path(project_root, str(input_path))
    output_argument = output_path.as_posix() if isinstance(output_path, Path) else output_path
    validated_output = _private_output_path(project_root, output_argument)
    raw = _read_regular_no_follow(validated_input, max_bytes=_MAX_HAR_BYTES)
    digest = hashlib.sha256(raw).hexdigest()
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HarAnalysisError("input is not valid UTF-8 HAR JSON") from exc
    result = analyze_har(parsed, source_sha256=digest)
    _write_private_registry(validated_output, result)
    return result


def extract_public_place_api_templates_from_har_file(
    input_path: str | Path,
    public_place_id: str,
) -> dict[str, object]:
    """Safely read one approved external HAR and delegate parsed extraction.

    This is separate from ``sanitize_har_file`` so the narrow extractor can
    skip malformed unrelated URLs without weakening the existing sanitizer.
    """

    project_root = _approved_project_root()
    validated_input = _external_har_path(project_root, str(input_path))
    raw = _read_regular_no_follow(validated_input, max_bytes=_MAX_HAR_BYTES)
    try:
        parsed = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_json_constant,
            parse_float=_strict_json_float,
            object_pairs_hook=_reject_duplicate_json_object,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError, OverflowError) as exc:
        raise HarAnalysisError("input is not valid strict UTF-8 HAR JSON") from exc

    from .public_place_api_template import (
        PublicPlaceApiTemplateError,
        extract_public_place_api_templates,
    )

    try:
        return extract_public_place_api_templates(parsed, public_place_id)
    except PublicPlaceApiTemplateError as exc:
        raise HarAnalysisError("HAR template extraction input validation failed") from exc


extract_public_place_api_template_from_har_file = extract_public_place_api_templates_from_har_file
extract_public_place_api_template_candidates_from_har_file = (
    extract_public_place_api_templates_from_har_file
)


class _SilentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliArgumentError("invalid arguments")

    def exit(self, status: int = 0, message: str | None = None) -> None:
        raise CliArgumentError("invalid arguments")


def _parser() -> argparse.ArgumentParser:
    parser = _SilentParser(prog="har-observations", add_help=False)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    return parser


def _emit(value: dict[str, object]) -> None:
    print(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def run(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    cwd = Path(os.path.abspath(Path.cwd()))
    _assert_no_link_components(cwd, UnsafeOutputLocation)
    project_root = _approved_project_root()
    if cwd.resolve(strict=True) != project_root:
        raise UnsafeOutputLocation("not an approved project root")
    result = sanitize_har_file(args.input, args.output)
    _emit(
        {
            "ok": True,
            "observations": len(result["observations"]),
            "excluded_sensitive_entries": result["excluded_sensitive_entry_count"],
            "output": args.output,
        }
    )
    return 0


def main() -> int:
    try:
        return run()
    except UnsafeInputLocation:
        _emit({"ok": False, "error": "UNSAFE_INPUT_LOCATION", "message": "raw HAR input location rejected"})
    except UnsafeOutputLocation:
        _emit({"ok": False, "error": "UNSAFE_OUTPUT", "message": "sanitized output path rejected"})
    except HarAnalysisError:
        _emit({"ok": False, "error": "INVALID_HAR", "message": "HAR validation failed"})
    except CliArgumentError:
        _emit({"ok": False, "error": "ARGUMENT_ERROR", "message": "invalid command arguments"})
    except Exception:
        _emit({"ok": False, "error": "INTERNAL_ERROR", "message": "unexpected failure"})
    return 2


if __name__ == "__main__":
    sys.exit(main())
