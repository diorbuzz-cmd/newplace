from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import NoReturn
from urllib.parse import urlsplit


PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1 = "PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1"
CONTRACT_VERSION = PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1
PUBLIC_PLACE_ID_PLACEHOLDER = "$PUBLIC_PLACE_ID"

_MAX_HAR_ENTRIES = 10_000
_MAX_URL_BYTES = 65_536
_MAX_JSON_BODY_BYTES = 8 * 1024 * 1024
_MAX_JSON_DEPTH = 32
_MAX_JSON_NODES = 100_000
_MAX_JSON_STRING_BYTES = 1024 * 1024
_MAX_JSON_KEY_BYTES = 256
_MAX_GRAPHQL_OPERATIONS = 100
_MAX_PUBLIC_PLACE_ID_DIGITS = 20
_MAX_SCHEMA_DEPTH = 24
_MAX_SCHEMA_NODES = 50_000

_FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_NUMERIC_ID_RE = re.compile(r"^[0-9]+$")
_GRAPHQL_NUMBER_RE = re.compile(
    r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
)
_REST_URL_RE = re.compile(
    r"^https://map\.naver\.com/p/api/place/(type|marker|summary)/([0-9]+)$"
)
_GRAPHQL_URLS = frozenset(
    {
        "https://pcmap-api.place.naver.com/graphql",
        "https://bff-gateway.place.naver.com/graphql",
    }
)
_TARGET_HOSTS = frozenset(
    {"pcmap-api.place.naver.com", "bff-gateway.place.naver.com", "map.naver.com"}
)
_APPROVED_BINDING_FIELD_NAMES = frozenset({"id", "placeId"})
_PLACE_ENTITY_FIELD_NAMES = frozenset({"place", "business", "restaurant", "store"})
_OTHER_SCOPE_KEYS = frozenset(
    {
        "bookingbusinessid",
        "businessid",
        "channelid",
        "placeseq",
        "smartplaceplaceid",
        "storeid",
    }
)
_AUTH_FRAGMENTS = (
    "accesstoken",
    "apikey",
    "authorization",
    "authenticate",
    "authentication",
    "bearer",
    "credential",
    "csrf",
    "login",
    "logout",
    "oauth",
    "password",
    "refreshtoken",
    "session",
    "signature",
    "signin",
    "signout",
    "token",
    "cookie",
    "secret",
    "jwt",
)
_REVIEW_IDENTIFIERS = frozenset(
    {
        "getratingreviews",
        "getreviewitems",
        "getvisitorreview",
        "getvisitorreviews",
        "ratingreview",
        "ratingreviewitem",
        "ratingreviewitems",
        "ratingreviews",
        "reviewbody",
        "reviewcontent",
        "reviewid",
        "reviewitem",
        "reviewitems",
        "reviewtext",
        "reviewer",
        "reviewername",
        "userreviews",
        "visitorreview",
        "visitorreviewitem",
        "visitorreviewitems",
        "visitorreviews",
    }
)
_EXCLUSION_REASONS = (
    "MALFORMED_ENTRY",
    "MALFORMED_URL",
    "URL_ANOMALY",
    "UNAPPROVED_EXCHANGE",
    "NON_SUCCESS_RESPONSE",
    "MISSING_JSON_BODY",
    "INVALID_JSON_BODY",
    "JSON_BODY_LIMIT",
    "INVALID_REQUEST_SHAPE",
    "INVALID_RESPONSE_SHAPE",
    "BATCH_LENGTH_MISMATCH",
    "MUTATION_OPERATION",
    "NON_QUERY_OPERATION",
    "SENSITIVE_OPERATION",
    "REVIEW_OPERATION",
    "UNAPPROVED_REQUEST_SHAPE",
    "WRONG_PLACE_SCOPE",
    "NO_TARGET_BINDING",
    "TARGET_ID_REMAINS",
)


class PublicPlaceApiTemplateError(ValueError):
    """Raised when the parsed HAR boundary itself is invalid."""


@dataclass(frozen=True)
class _RejectedCandidate(Exception):
    reason: str


@dataclass
class _TreeBudget:
    nodes: int = 0

    def touch(self, depth: int) -> None:
        self.nodes += 1
        if depth > _MAX_JSON_DEPTH or self.nodes > _MAX_JSON_NODES:
            raise _RejectedCandidate("JSON_BODY_LIMIT")


@dataclass
class _SchemaBudget:
    nodes: int = 0

    def touch(self, depth: int) -> None:
        self.nodes += 1
        if depth > _MAX_SCHEMA_DEPTH or self.nodes > _MAX_SCHEMA_NODES:
            raise _RejectedCandidate("JSON_BODY_LIMIT")


@dataclass(frozen=True)
class _ApprovedExchange:
    kind: str
    method: str
    endpoint: str
    route: str = ""
    path_place_id: str = ""


def _normalized_name(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _is_auth_name(value: str) -> bool:
    normalized = _normalized_name(value)
    return normalized == "auth" or any(fragment in normalized for fragment in _AUTH_FRAGMENTS)


def _is_review_name(value: str) -> bool:
    normalized = _normalized_name(value)
    if normalized in _REVIEW_IDENTIFIERS:
        return True
    if "review" not in normalized:
        return False
    aggregate_suffixes = (
        "average",
        "averages",
        "count",
        "counts",
        "rating",
        "ratings",
        "score",
        "scores",
        "stat",
        "stats",
        "statistics",
        "summary",
        "summaries",
        "total",
        "totals",
    )
    return not normalized.endswith(aggregate_suffixes)


def _reject_json_constant(_value: str) -> NoReturn:
    raise ValueError("non-finite JSON number")


def _strict_json_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("non-finite JSON number")
    return result


def _reject_duplicate_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _validate_json_tree(
    value: object,
    *,
    depth: int = 0,
    budget: _TreeBudget | None = None,
) -> None:
    budget = budget or _TreeBudget()
    budget.touch(depth)
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str:
                raise _RejectedCandidate("INVALID_JSON_BODY")
            try:
                key_bytes = key.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise _RejectedCandidate("INVALID_JSON_BODY") from exc
            if not key_bytes or len(key_bytes) > _MAX_JSON_KEY_BYTES:
                raise _RejectedCandidate("JSON_BODY_LIMIT")
            _validate_json_tree(child, depth=depth + 1, budget=budget)
        return
    if type(value) is list:
        for child in value:
            _validate_json_tree(child, depth=depth + 1, budget=budget)
        return
    if type(value) is str:
        try:
            encoded = value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise _RejectedCandidate("INVALID_JSON_BODY") from exc
        if len(encoded) > _MAX_JSON_STRING_BYTES:
            raise _RejectedCandidate("JSON_BODY_LIMIT")
        return
    if value is None or type(value) in {bool, int}:
        return
    if type(value) is float and math.isfinite(value):
        return
    raise _RejectedCandidate("INVALID_JSON_BODY")


def _strict_json_body(text: object) -> object:
    if type(text) is not str:
        raise _RejectedCandidate("MISSING_JSON_BODY")
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise _RejectedCandidate("INVALID_JSON_BODY") from exc
    if len(encoded) > _MAX_JSON_BODY_BYTES:
        raise _RejectedCandidate("JSON_BODY_LIMIT")
    try:
        value = json.loads(
            text,
            parse_constant=_reject_json_constant,
            parse_float=_strict_json_float,
            object_pairs_hook=_reject_duplicate_object,
        )
    except (json.JSONDecodeError, RecursionError, ValueError, OverflowError) as exc:
        raise _RejectedCandidate("INVALID_JSON_BODY") from exc
    _validate_json_tree(value)
    return value


def _request_json(entry: dict[str, object]) -> object:
    request = entry.get("request")
    if type(request) is not dict:
        raise _RejectedCandidate("MALFORMED_ENTRY")
    post_data = request.get("postData")
    if type(post_data) is not dict:
        raise _RejectedCandidate("MISSING_JSON_BODY")
    return _strict_json_body(post_data.get("text"))


def _response_json(entry: dict[str, object]) -> object:
    response = entry.get("response")
    if type(response) is not dict:
        raise _RejectedCandidate("MALFORMED_ENTRY")
    status = response.get("status")
    if type(status) is not int or type(status) is bool or not 200 <= status < 300:
        raise _RejectedCandidate("NON_SUCCESS_RESPONSE")
    content = response.get("content")
    if type(content) is not dict or content.get("encoding") is not None:
        raise _RejectedCandidate("MISSING_JSON_BODY")
    return _strict_json_body(content.get("text"))


def _raw_url_classification(request: dict[str, object]) -> _ApprovedExchange | str:
    method = request.get("method")
    raw_url = request.get("url")
    if type(method) is not str or type(raw_url) is not str:
        return "MALFORMED_URL"
    try:
        encoded = raw_url.encode("ascii")
    except UnicodeEncodeError:
        return "MALFORMED_URL"
    if (
        not encoded
        or len(encoded) > _MAX_URL_BYTES
        or any(byte <= 0x20 or byte == 0x7F for byte in encoded)
        or "\\" in raw_url
    ):
        return "MALFORMED_URL"
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except ValueError:
        return "MALFORMED_URL"
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith("/")
    ):
        return "MALFORMED_URL"

    host = parsed.hostname.casefold()
    target_like = host in _TARGET_HOSTS
    if target_like and (
        parsed.scheme != "https"
        or port is not None
        or parsed.query
        or parsed.fragment
        or "%" in raw_url
    ):
        return "URL_ANOMALY"

    if raw_url in _GRAPHQL_URLS:
        if method != "POST":
            return "UNAPPROVED_EXCHANGE"
        return _ApprovedExchange("graphql", method, raw_url)

    rest_match = _REST_URL_RE.fullmatch(raw_url)
    if rest_match is not None:
        if method != "GET":
            return "UNAPPROVED_EXCHANGE"
        route, place_id = rest_match.groups()
        endpoint = f"https://map.naver.com/p/api/place/{route}/{PUBLIC_PLACE_ID_PLACEHOLDER}"
        return _ApprovedExchange("rest", method, endpoint, route, place_id)

    if target_like:
        return "URL_ANOMALY"
    return "UNAPPROVED_EXCHANGE"


def _ensure_safe_field_names(value: object) -> None:
    if type(value) is dict:
        for key, child in value.items():
            if not _FIELD_RE.fullmatch(key):
                raise _RejectedCandidate("UNAPPROVED_REQUEST_SHAPE")
            if _is_auth_name(key):
                raise _RejectedCandidate("SENSITIVE_OPERATION")
            if _is_review_name(key):
                raise _RejectedCandidate("REVIEW_OPERATION")
            _ensure_safe_field_names(child)
    elif type(value) is list:
        for child in value:
            _ensure_safe_field_names(child)


def _json_path_child(path: str, key: str) -> str:
    if not _FIELD_RE.fullmatch(key):
        raise _RejectedCandidate("INVALID_RESPONSE_SHAPE")
    return f"{path}.{key}"


def _scalar_numeric_id(value: object) -> str | None:
    if type(value) is str and _NUMERIC_ID_RE.fullmatch(value):
        return value
    if type(value) is int and type(value) is not bool and value >= 0:
        return str(value)
    return None


def _is_id_scope_name(value: str) -> bool:
    normalized = _normalized_name(value)
    return normalized.endswith("id") or normalized in _OTHER_SCOPE_KEYS


def _sanitize_variables(
    value: object,
    target_id: str,
    *,
    path: str = "$.variables",
    bindings: list[str] | None = None,
) -> tuple[object, list[str]]:
    bindings = bindings if bindings is not None else []
    if type(value) is dict:
        result: dict[str, object] = {}
        for key, child in value.items():
            if not _FIELD_RE.fullmatch(key):
                raise _RejectedCandidate("UNAPPROVED_REQUEST_SHAPE")
            if _is_auth_name(key):
                raise _RejectedCandidate("SENSITIVE_OPERATION")
            if _is_review_name(key):
                raise _RejectedCandidate("REVIEW_OPERATION")
            normalized = _normalized_name(key)
            child_path = f"{path}.{key}"
            scoped_id = _scalar_numeric_id(child)
            if key in _APPROVED_BINDING_FIELD_NAMES:
                if scoped_id != target_id:
                    raise _RejectedCandidate("WRONG_PLACE_SCOPE")
                result[key] = PUBLIC_PLACE_ID_PLACEHOLDER
                bindings.append(child_path)
            elif normalized in _OTHER_SCOPE_KEYS or (
                normalized.endswith("id")
                and (scoped_id is not None or type(child) in {dict, list})
            ):
                raise _RejectedCandidate("WRONG_PLACE_SCOPE")
            else:
                sanitized, bindings = _sanitize_variables(
                    child,
                    target_id,
                    path=child_path,
                    bindings=bindings,
                )
                result[key] = sanitized
        return result, bindings
    if type(value) is list:
        result_list: list[object] = []
        for index, child in enumerate(value):
            sanitized, bindings = _sanitize_variables(
                child,
                target_id,
                path=f"{path}[{index}]",
                bindings=bindings,
            )
            result_list.append(sanitized)
        return result_list, bindings
    if type(value) is str:
        normalized = _normalized_name(value)
        if normalized == "auth" or any(fragment in normalized for fragment in _AUTH_FRAGMENTS):
            raise _RejectedCandidate("SENSITIVE_OPERATION")
        if "review" in normalized:
            raise _RejectedCandidate("REVIEW_OPERATION")
        # Uncontracted request strings may be cursors, secrets, or user text.
        raise _RejectedCandidate("UNAPPROVED_REQUEST_SHAPE")
    return value, bindings


def _is_graphql_name_start(character: str) -> bool:
    return character == "_" or "A" <= character <= "Z" or "a" <= character <= "z"


def _is_graphql_name_continue(character: str) -> bool:
    return _is_graphql_name_start(character) or "0" <= character <= "9"


def _query_name_reason(name: str) -> str | None:
    if _is_auth_name(name):
        return "SENSITIVE_OPERATION"
    if _is_review_name(name):
        return "REVIEW_OPERATION"
    return None


def _graphql_value_scope_name(significant: list[tuple[str, str]]) -> str:
    if (
        len(significant) >= 2
        and significant[-2][0] == "NAME"
        and significant[-1] == ("PUNCT", ":")
    ):
        return significant[-2][1]
    if not significant or significant[-1] != ("PUNCT", "="):
        return ""

    cursor = len(significant) - 2
    while cursor >= 0 and (
        significant[cursor][0] == "NAME"
        or significant[cursor] in {
            ("PUNCT", "!"),
            ("PUNCT", "["),
            ("PUNCT", "]"),
        }
    ):
        cursor -= 1
    if (
        cursor >= 2
        and significant[cursor] == ("PUNCT", ":")
        and significant[cursor - 1][0] == "NAME"
        and significant[cursor - 2] == ("PUNCT", "$")
    ):
        return significant[cursor - 1][1]
    return ""


def _scan_graphql_query(query: object, target_id: str) -> tuple[str, list[str], list[str]]:
    if type(query) is not str or not query.strip():
        raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
    try:
        encoded = query.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise _RejectedCandidate("INVALID_REQUEST_SHAPE") from exc
    if len(encoded) > _MAX_JSON_STRING_BYTES:
        raise _RejectedCandidate("JSON_BODY_LIMIT")

    output: list[str] = []
    names: list[str] = []
    significant: list[tuple[str, str]] = []
    bindings: list[str] = []
    index = 0
    while index < len(query):
        character = query[index]
        if character == "#":
            end = query.find("\n", index)
            if end < 0:
                break
            # Comments are semantically irrelevant and may contain capture values.
            output.append("\n")
            index = end + 1
            continue
        if query.startswith('"""', index):
            end = query.find('"""', index + 3)
            if end < 0:
                raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
            raise _RejectedCandidate("UNAPPROVED_REQUEST_SHAPE")
        if character == '"':
            end = index + 1
            escaped = False
            while end < len(query):
                current = query[end]
                if escaped:
                    escaped = False
                elif current == "\\":
                    escaped = True
                elif current == '"':
                    break
                end += 1
            if end >= len(query):
                raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
            raw_literal = query[index : end + 1]
            try:
                literal = json.loads(raw_literal)
            except (json.JSONDecodeError, ValueError) as exc:
                raise _RejectedCandidate("INVALID_REQUEST_SHAPE") from exc
            if type(literal) is not str:
                raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
            scope_name = _graphql_value_scope_name(significant)
            literal_id = literal if _NUMERIC_ID_RE.fullmatch(literal) else None
            if scope_name in _APPROVED_BINDING_FIELD_NAMES:
                if literal_id != target_id:
                    raise _RejectedCandidate("WRONG_PLACE_SCOPE")
                if raw_literal != json.dumps(target_id):
                    raise _RejectedCandidate("UNAPPROVED_REQUEST_SHAPE")
                output.append(json.dumps(PUBLIC_PLACE_ID_PLACEHOLDER))
                bindings.append("$.query")
            elif _is_id_scope_name(scope_name) and literal_id is not None:
                raise _RejectedCandidate("WRONG_PLACE_SCOPE")
            elif literal == target_id:
                raise _RejectedCandidate("WRONG_PLACE_SCOPE")
            else:
                normalized_literal = _normalized_name(literal)
                if normalized_literal == "auth" or any(
                    fragment in normalized_literal for fragment in _AUTH_FRAGMENTS
                ):
                    raise _RejectedCandidate("SENSITIVE_OPERATION")
                if "review" in normalized_literal:
                    raise _RejectedCandidate("REVIEW_OPERATION")
                raise _RejectedCandidate("UNAPPROVED_REQUEST_SHAPE")
            significant.append(("STRING", literal))
            index = end + 1
            continue
        if _is_graphql_name_start(character):
            end = index + 1
            while end < len(query) and _is_graphql_name_continue(query[end]):
                end += 1
            name = query[index:end]
            reason = _query_name_reason(name)
            if reason is not None:
                raise _RejectedCandidate(reason)
            names.append(name)
            significant.append(("NAME", name))
            output.append(name)
            index = end
            continue
        if "0" <= character <= "9" or (
            character == "-" and index + 1 < len(query) and query[index + 1].isdigit()
        ):
            match = _GRAPHQL_NUMBER_RE.match(query, index)
            if match is None:
                raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
            end = match.end()
            if (
                (index > 0 and query[index - 1] in ".+-")
                or (
                    end < len(query)
                    and (_is_graphql_name_continue(query[end]) or query[end] in ".+-")
                )
            ):
                raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
            number = match.group(0)
            scope_name = _graphql_value_scope_name(significant)
            is_int_value = "." not in number and "e" not in number.casefold()
            if scope_name in _APPROVED_BINDING_FIELD_NAMES:
                if not is_int_value or number != target_id:
                    raise _RejectedCandidate("WRONG_PLACE_SCOPE")
                output.append(PUBLIC_PLACE_ID_PLACEHOLDER)
                bindings.append("$.query")
            elif _is_id_scope_name(scope_name) and is_int_value:
                raise _RejectedCandidate("WRONG_PLACE_SCOPE")
            elif is_int_value and number == target_id:
                raise _RejectedCandidate("WRONG_PLACE_SCOPE")
            else:
                output.append(number)
            significant.append(("NUMBER", number))
            index = end
            continue
        if character == "$":
            scope_name = _graphql_value_scope_name(significant)
            if scope_name:
                variable_start = index + 1
                if variable_start >= len(query) or not _is_graphql_name_start(
                    query[variable_start]
                ):
                    raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
                variable_end = variable_start + 1
                while variable_end < len(query) and _is_graphql_name_continue(
                    query[variable_end]
                ):
                    variable_end += 1
                variable_name = query[variable_start:variable_end]
                if scope_name in _APPROVED_BINDING_FIELD_NAMES:
                    if variable_name not in _APPROVED_BINDING_FIELD_NAMES:
                        raise _RejectedCandidate("WRONG_PLACE_SCOPE")
                elif _is_id_scope_name(scope_name):
                    raise _RejectedCandidate("WRONG_PLACE_SCOPE")
        if character in "[{":
            scope_name = _graphql_value_scope_name(significant)
            variable_type_start = (
                character == "["
                and len(significant) >= 3
                and significant[-1] == ("PUNCT", ":")
                and significant[-2][0] == "NAME"
                and significant[-3] == ("PUNCT", "$")
            )
            if scope_name and _is_id_scope_name(scope_name) and not variable_type_start:
                raise _RejectedCandidate("WRONG_PLACE_SCOPE")
        if character in "!$():=@[]{|}&,":
            significant.append(("PUNCT", character))
        output.append(character)
        index += 1

    normalized_names = {_normalized_name(name) for name in names}
    if "mutation" in normalized_names:
        raise _RejectedCandidate("MUTATION_OPERATION")
    if "subscription" in normalized_names:
        raise _RejectedCandidate("NON_QUERY_OPERATION")
    first_name = _normalized_name(names[0]) if names else ""
    if not query.lstrip().startswith("{") and first_name != "query":
        raise _RejectedCandidate("NON_QUERY_OPERATION")
    return "".join(output), sorted(set(bindings)), names


def _operation_name(value: object) -> str:
    if value is None:
        return ""
    if type(value) is not str or not _FIELD_RE.fullmatch(value):
        raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
    if _is_auth_name(value):
        raise _RejectedCandidate("SENSITIVE_OPERATION")
    if _is_review_name(value):
        raise _RejectedCandidate("REVIEW_OPERATION")
    return value


def _sanitize_graphql_operation(
    operation: object,
    target_id: str,
) -> tuple[dict[str, object], str, list[str]]:
    if type(operation) is not dict:
        raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
    if any(key not in {"operationName", "query", "variables"} for key in operation):
        raise _RejectedCandidate("UNAPPROVED_REQUEST_SHAPE")
    operation_name = _operation_name(operation.get("operationName"))
    sanitized_query, query_bindings, _names = _scan_graphql_query(operation.get("query"), target_id)
    variables = operation.get("variables", {})
    if type(variables) is not dict:
        raise _RejectedCandidate("INVALID_REQUEST_SHAPE")
    sanitized_variables, variable_bindings = _sanitize_variables(variables, target_id)
    bindings = sorted(set(variable_bindings + query_bindings))
    if not bindings:
        raise _RejectedCandidate("NO_TARGET_BINDING")

    request_template: dict[str, object] = {
        "query": sanitized_query,
        "variables": sanitized_variables,
    }
    if operation_name:
        request_template["operationName"] = operation_name
    _ensure_safe_field_names(request_template)
    serialized = json.dumps(
        request_template,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    if target_id in serialized:
        raise _RejectedCandidate("TARGET_ID_REMAINS")
    return request_template, operation_name, bindings


def _response_key_safety(value: object) -> None:
    if type(value) is dict:
        for key, child in value.items():
            if not _FIELD_RE.fullmatch(key):
                raise _RejectedCandidate("INVALID_RESPONSE_SHAPE")
            if _is_auth_name(key):
                raise _RejectedCandidate("SENSITIVE_OPERATION")
            if _is_review_name(key):
                raise _RejectedCandidate("REVIEW_OPERATION")
            _response_key_safety(child)
    elif type(value) is list:
        for child in value:
            _response_key_safety(child)


def _response_scope_check(
    value: object,
    target_id: str,
    response_kind: str,
    *,
    container_names: tuple[str, ...] = (),
) -> None:
    if type(value) is dict:
        for key, child in value.items():
            normalized = _normalized_name(key)
            if _approved_response_id_location(response_kind, container_names, key):
                if _scalar_numeric_id(child) != target_id:
                    raise _RejectedCandidate("WRONG_PLACE_SCOPE")
            elif normalized in _OTHER_SCOPE_KEYS:
                raise _RejectedCandidate("WRONG_PLACE_SCOPE")
            _response_scope_check(
                child,
                target_id,
                response_kind,
                container_names=container_names + (key,),
            )
    elif type(value) is list:
        for child in value:
            _response_scope_check(
                child,
                target_id,
                response_kind,
                container_names=container_names,
            )


def _approved_response_id_location(
    response_kind: str,
    container_names: tuple[str, ...],
    field_name: str,
) -> bool:
    if field_name not in _APPROVED_BINDING_FIELD_NAMES:
        return False
    if response_kind == "graphql":
        return (
            len(container_names) == 2
            and container_names[0] == "data"
            and container_names[1] in _PLACE_ENTITY_FIELD_NAMES
        )
    if response_kind == "rest":
        return (
            not container_names
            or container_names == ("data",)
            or (
                len(container_names) == 1
                and container_names[0] in _PLACE_ENTITY_FIELD_NAMES
            )
            or (
                len(container_names) == 2
                and container_names[0] == "data"
                and container_names[1] in _PLACE_ENTITY_FIELD_NAMES
            )
        )
    return False


def _response_id_paths(
    value: object,
    target_id: str,
    response_kind: str,
    *,
    path: str = "$",
    container_names: tuple[str, ...] = (),
    found: list[str] | None = None,
) -> list[str]:
    found = found if found is not None else []
    if type(value) is dict:
        for key in sorted(value):
            child = value[key]
            child_path = _json_path_child(path, key)
            if (
                _approved_response_id_location(response_kind, container_names, key)
                and _scalar_numeric_id(child) == target_id
            ):
                found.append(child_path)
            _response_id_paths(
                child,
                target_id,
                response_kind,
                path=child_path,
                container_names=container_names + (key,),
                found=found,
            )
    elif type(value) is list:
        for index, child in enumerate(value):
            _response_id_paths(
                child,
                target_id,
                response_kind,
                path=f"{path}[{index}]",
                container_names=container_names,
                found=found,
            )
    return found


def _schema(value: object, *, depth: int = 0, budget: _SchemaBudget | None = None) -> object:
    budget = budget or _SchemaBudget()
    budget.touch(depth)
    if type(value) is dict:
        return {
            "object": {
                key: _schema(value[key], depth=depth + 1, budget=budget)
                for key in sorted(value)
            }
        }
    if type(value) is list:
        item_schemas: dict[str, object] = {}
        for child in value:
            child_schema = _schema(child, depth=depth + 1, budget=budget)
            canonical = json.dumps(child_schema, sort_keys=True, separators=(",", ":"))
            item_schemas[canonical] = child_schema
        return {"array": [item_schemas[key] for key in sorted(item_schemas)]}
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
    raise _RejectedCandidate("INVALID_RESPONSE_SHAPE")


def _schema_fingerprint(value: object) -> str:
    schema = _schema(value)
    canonical = json.dumps(
        schema,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    domain = (PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1 + ":RESPONSE_SCHEMA\0").encode("ascii")
    return hashlib.sha256(domain + canonical).hexdigest()


def _response_metadata(
    response: dict[str, object],
    target_id: str,
    response_kind: str,
) -> dict[str, object]:
    _response_key_safety(response)
    _response_scope_check(response, target_id, response_kind)
    top_level_keys = sorted(response)
    data = response.get("data")
    data_keys = sorted(data) if type(data) is dict else []
    return {
        "response_top_level_keys": top_level_keys,
        "response_data_keys": data_keys,
        "response_place_id_paths": sorted(
            set(_response_id_paths(response, target_id, response_kind))
        ),
        "response_schema_fingerprint": _schema_fingerprint(response),
    }


def _candidate(
    exchange: _ApprovedExchange,
    request_template: dict[str, object],
    operation_name: str,
    binding_paths: list[str],
    response: dict[str, object],
    target_id: str,
    *,
    batch_index: int | None = None,
) -> dict[str, object]:
    metadata = _response_metadata(response, target_id, exchange.kind)
    status = "VERIFIED" if binding_paths and metadata["response_place_id_paths"] else "REVIEW_PENDING"
    candidate: dict[str, object] = {
        "endpoint": exchange.endpoint,
        "method": exchange.method,
        "request_template": request_template,
        "operation_name": operation_name,
        "place_id_binding_paths": binding_paths,
        **metadata,
        "status": status,
    }
    if batch_index is not None:
        candidate["batch_request_index"] = batch_index
        candidate["batch_response_index"] = batch_index
    serialized = json.dumps(
        candidate,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    if target_id in serialized:
        raise _RejectedCandidate("TARGET_ID_REMAINS")
    return candidate


def _increment(excluded_counts: dict[str, int], reason: str) -> None:
    if reason not in excluded_counts:
        reason = "MALFORMED_ENTRY"
    excluded_counts[reason] += 1


def _graphql_candidates(
    entry: dict[str, object],
    exchange: _ApprovedExchange,
    target_id: str,
    excluded_counts: dict[str, int],
) -> list[dict[str, object]]:
    try:
        request_body = _request_json(entry)
        response_body = _response_json(entry)
    except _RejectedCandidate as rejected:
        _increment(excluded_counts, rejected.reason)
        return []

    request_is_batch = type(request_body) is list
    if request_is_batch:
        operations = request_body
        if not operations or len(operations) > _MAX_GRAPHQL_OPERATIONS:
            _increment(excluded_counts, "INVALID_REQUEST_SHAPE")
            return []
        if (
            type(response_body) is not list
            or len(response_body) != len(operations)
            or any(type(item) is not dict for item in response_body)
        ):
            _increment(excluded_counts, "BATCH_LENGTH_MISMATCH")
            return []
        responses = response_body
    else:
        if type(request_body) is not dict:
            _increment(excluded_counts, "INVALID_REQUEST_SHAPE")
            return []
        if type(response_body) is not dict:
            _increment(excluded_counts, "INVALID_RESPONSE_SHAPE")
            return []
        operations = [request_body]
        responses = [response_body]

    candidates: list[dict[str, object]] = []
    for index, operation in enumerate(operations):
        try:
            request_template, operation_name, binding_paths = _sanitize_graphql_operation(
                operation, target_id
            )
            candidate = _candidate(
                exchange,
                request_template,
                operation_name,
                binding_paths,
                responses[index],
                target_id,
                batch_index=index if request_is_batch else None,
            )
        except _RejectedCandidate as rejected:
            _increment(excluded_counts, rejected.reason)
            continue
        candidates.append(candidate)
    return candidates


def _rest_candidates(
    entry: dict[str, object],
    exchange: _ApprovedExchange,
    target_id: str,
    excluded_counts: dict[str, int],
) -> list[dict[str, object]]:
    if exchange.path_place_id != target_id:
        _increment(excluded_counts, "WRONG_PLACE_SCOPE")
        return []
    try:
        response_body = _response_json(entry)
        if type(response_body) is not dict:
            raise _RejectedCandidate("INVALID_RESPONSE_SHAPE")
        path = f"/p/api/place/{exchange.route}/{PUBLIC_PLACE_ID_PLACEHOLDER}"
        candidate = _candidate(
            exchange,
            {"path": path},
            "",
            ["$.path"],
            response_body,
            target_id,
        )
    except _RejectedCandidate as rejected:
        _increment(excluded_counts, rejected.reason)
        return []
    return [candidate]


def extract_public_place_api_templates(
    har_document: object,
    public_place_id: str,
) -> dict[str, object]:
    """Extract sanitized Place API request-template candidates from a parsed HAR object.

    This function performs no file or network I/O. Candidate-level failures are
    represented only by bounded reason-code counts; raw request/response values
    are never returned or included in exception messages.
    """

    if (
        type(public_place_id) is not str
        or not _NUMERIC_ID_RE.fullmatch(public_place_id)
        or len(public_place_id) > _MAX_PUBLIC_PLACE_ID_DIGITS
    ):
        raise PublicPlaceApiTemplateError("public Place ID must be a bounded numeric string")
    if type(har_document) is not dict or type(har_document.get("log")) is not dict:
        raise PublicPlaceApiTemplateError("HAR root must contain a log object")
    entries = har_document["log"].get("entries")
    if type(entries) is not list:
        raise PublicPlaceApiTemplateError("HAR entries must be an array")
    if len(entries) > _MAX_HAR_ENTRIES:
        raise PublicPlaceApiTemplateError("HAR entry count exceeds the limit")

    excluded_counts = {reason: 0 for reason in _EXCLUSION_REASONS}
    candidates: list[dict[str, object]] = []
    for entry in entries:
        if type(entry) is not dict:
            _increment(excluded_counts, "MALFORMED_ENTRY")
            continue
        request = entry.get("request")
        if type(request) is not dict:
            _increment(excluded_counts, "MALFORMED_ENTRY")
            continue

        classification = _raw_url_classification(request)
        if type(classification) is str:
            _increment(excluded_counts, classification)
            continue

        if classification.kind == "graphql":
            candidates.extend(
                _graphql_candidates(entry, classification, public_place_id, excluded_counts)
            )
        else:
            candidates.extend(_rest_candidates(entry, classification, public_place_id, excluded_counts))

    result: dict[str, object] = {
        "contract_version": PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1,
        "entry_count": len(entries),
        "candidate_count": len(candidates),
        "excluded_counts": excluded_counts,
        "candidates": candidates,
    }
    return result


# Explicit aliases keep callers readable while preserving a single implementation.
extract_public_place_api_template = extract_public_place_api_templates
extract_public_place_api_template_candidates = extract_public_place_api_templates
extract_templates_from_parsed_har = extract_public_place_api_templates
