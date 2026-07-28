from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Mapping
from urllib.parse import urlsplit

from .store_research import InvalidPublicPlaceUrl, canonical_public_place_url


BROWSER_CAPTURE_CONTRACT_VERSION = "BROWSER_NETWORK_CAPTURE_V1"
_MAX_EXCHANGES = 64
_MAX_EXCHANGE_BYTES = 2_000_000
_MAX_TOTAL_BYTES = 8_000_000
_MAX_TEXT_CHARS = 200
_MAX_OFFERINGS = 20
_MAX_PUBLIC_CANDIDATES = 50
_MAX_AGGREGATE_CANDIDATES = 100
_MAX_SCORE_CANDIDATES = 100
_MAX_JSON_DEPTH = 64
_MAX_JSON_NODES = 20_000
_MAX_JSON_KEY_CHARS = 200
_MAX_SAFE_INTEGER = 10**18

_CAPTURE_PATH_RE = re.compile(r"^/p/entry/place/([0-9]+)$")
_CAPTURE_RESPONSE_URL = "https://pcmap-api.place.naver.com/graphql"
_SCOPE_KEY = "placeId"
_SENSITIVE_KEY_MARKERS = frozenset(
    (
        "authorization",
        "bearer",
        "cookie",
        "credential",
        "jwt",
        "privatekey",
        "signature",
        "accesstoken",
        "refreshtoken",
        "session",
        "sessionid",
        "password",
        "passwd",
        "secret",
        "token",
        "apikey",
    )
)
_REVIEW_AGGREGATE_KEYS = frozenset(
    (
        "reviewaggregate",
        "reviewanalysis",
        "reviewcount",
        "reviewstats",
        "reviewstatistics",
        "reviewsummary",
        "totalreviewcount",
        "visitorreviewcount",
        "visitorreviewstats",
    )
)
_REVIEW_ITEM_CONTAINER_KEYS = frozenset(
    ("content", "contents", "entries", "entry", "item", "items", "list", "records")
)
_PERSONAL_CONTENT_KEYS = frozenset(
    (
        "author",
        "body",
        "comment",
        "comments",
        "myrecentvisit",
        "nickname",
        "photoviewer",
        "profile",
        "reviewbody",
        "reviewtext",
        "user",
        "usercontents",
        "users",
        "visitorcontents",
        "visitors",
    )
)
_IDENTITY_NAME_KEYS = frozenset(("name", "businessname", "displayname", "placename"))
_IDENTITY_CATEGORY_KEYS = frozenset(
    ("category", "categoryname", "businesscategory", "categorydescription")
)
_IDENTITY_DESCRIPTION_KEYS = frozenset(
    ("description", "businessdescription", "introduction", "intro")
)
_IDENTITY_ADDRESS_KEYS = frozenset(
    ("roadaddress", "address", "addressname", "streetaddress")
)
_OFFERING_CONTAINERS = frozenset(
    ("menus", "menu", "products", "product", "offerings", "offering", "services", "service")
)
_PUBLIC_CANDIDATE_CONTAINERS = frozenset(
    ("feeds", "feed", "announcements", "announcement", "coupons", "coupon", "news", "services")
)
_AGGREGATE_LABEL_CONTAINERS = frozenset(
    ("themes", "theme", "keywords", "keyword", "menus", "menu")
)
_SCORE_KEY_PARTS = ("score", "rating", "rank", "relevance")
_ALLOWED_EXCHANGE_KEYS = frozenset(
    (
        "request_id",
        "request_url",
        "method",
        "status",
        "mime_type",
        "request_body",
        "response_body",
    )
)
_SYNTHETIC_OPERATION_DATA_KEYS = {
    "SyntheticIdentity": (
        frozenset(("place",)),
        frozenset(
            (
                "place",
                "services",
                "service",
                "coupons",
                "coupon",
                "news",
                "feeds",
                "announcements",
            )
        ),
    ),
    "SyntheticReviewSummary": (
        frozenset(("visitorReviewStats",)),
        frozenset(("visitorReviewStats", "visitorReviews")),
    ),
}


class BrowserCaptureError(RuntimeError):
    pass


class BrowserCaptureDisabled(BrowserCaptureError):
    pass


class BrowserCaptureLimitExceeded(BrowserCaptureError):
    pass


class InvalidBrowserCaptureUrl(InvalidPublicPlaceUrl):
    pass


class DisabledBrowserCaptureAdapter:
    live_capture_enabled = False
    synthetic_only = False

    def capture(self, place_url: str) -> tuple[dict[str, object], ...]:
        canonical_browser_capture_url(place_url)
        raise BrowserCaptureDisabled("CAPTURE_DISABLED: live browser capture is disabled")


@dataclass(frozen=True, slots=True)
class BrowserCaptureResult:
    canonical_url: str
    public_place_id: str
    identity: Mapping[str, object]
    service_news_candidates: tuple[Mapping[str, object], ...]
    review_aggregate_candidates: tuple[Mapping[str, object], ...]
    score_like_unknown: tuple[Mapping[str, object], ...]
    excluded: tuple[Mapping[str, object], ...]

    def to_dict(self) -> dict[str, object]:
        excluded_counts = {
            reason: sum(1 for item in self.excluded if item.get("reason") == reason)
            for reason in sorted(
                {
                    str(item.get("reason"))
                    for item in self.excluded
                    if item.get("reason")
                }
            )
        }
        return {
            "contract_version": BROWSER_CAPTURE_CONTRACT_VERSION,
            "capture_mode": "SYNTHETIC",
            "mapping_status": "UNVERIFIED",
            "status": "OWNER_CONFIRMATION_REQUIRED",
            "canonical_url": self.canonical_url,
            "public_place_id": self.public_place_id,
            "identity": {
                "source_class": "BROWSER_OBSERVED_IDENTITY_CANDIDATE",
                "display_name": self.identity.get("display_name", ""),
                "category": self.identity.get("category", ""),
                "description": self.identity.get("description", ""),
                "address": self.identity.get("address", ""),
                "offerings": list(self.identity.get("offerings", ())),
            },
            "service_news_candidates": [dict(item) for item in self.service_news_candidates],
            "review_aggregate_candidates": [
                dict(item) for item in self.review_aggregate_candidates
            ],
            "score_like_unknown": [dict(item) for item in self.score_like_unknown],
            "excluded": [
                {"reason": reason, "count": count}
                for reason, count in excluded_counts.items()
            ],
            "excluded_counts": excluded_counts,
            "retention": {
                "raw_request_persisted": False,
                "raw_response_persisted": False,
                "har_persisted": False,
            },
        }


def canonical_browser_capture_url(url: str) -> str:
    if not isinstance(url, str) or any(
        ord(character) <= 0x20 or ord(character) == 0x7F for character in url
    ):
        raise InvalidBrowserCaptureUrl("browser capture URL contains unsafe characters")
    if "#" in url:
        raise InvalidBrowserCaptureUrl("browser capture fragments are not allowed")
    try:
        canonical_public_place_url(url)
        parsed = urlsplit(url)
    except (InvalidPublicPlaceUrl, ValueError) as exc:
        raise InvalidBrowserCaptureUrl(str(exc)) from exc
    if parsed.scheme.casefold() != "https" or (parsed.hostname or "").casefold() != "map.naver.com":
        raise InvalidBrowserCaptureUrl("browser capture requires https://map.naver.com")
    if parsed.port is not None or parsed.username is not None or parsed.password is not None:
        raise InvalidBrowserCaptureUrl("browser capture does not allow credentials or explicit ports")
    if "%" in parsed.path:
        raise InvalidBrowserCaptureUrl("percent-encoded browser capture paths are not allowed")
    match = _CAPTURE_PATH_RE.fullmatch(parsed.path)
    if match is None:
        raise InvalidBrowserCaptureUrl("browser capture requires an exact Place entry path")
    return f"https://map.naver.com/p/entry/place/{match.group(1)}"


class BrowserNetworkExtractor:
    def extract(
        self,
        place_url: str,
        exchanges: Iterable[Mapping[str, object]],
    ) -> BrowserCaptureResult:
        canonical_url = canonical_browser_capture_url(place_url)
        public_place_id = _CAPTURE_PATH_RE.fullmatch(urlsplit(canonical_url).path).group(1)  # type: ignore[union-attr]

        exclusions: list[dict[str, object]] = []
        identity_values: dict[str, list[str]] = {
            "display_name": [],
            "category": [],
            "description": [],
            "address": [],
        }
        offerings: list[str] = []
        public_candidates: list[dict[str, object]] = []
        aggregate_candidates: list[dict[str, object]] = []
        score_candidates: list[dict[str, object]] = []
        total_bytes = 0
        seen_request_ids: set[str] = set()

        for exchange_index, raw_exchange in enumerate(exchanges):
            if exchange_index >= _MAX_EXCHANGES:
                raise BrowserCaptureLimitExceeded(
                    "CAPTURE_LIMIT_EXCEEDED: too many synthetic exchanges"
                )
            if type(raw_exchange) is not dict or set(raw_exchange) != _ALLOWED_EXCHANGE_KEYS:
                exclusions.append(
                    {"exchange_index": exchange_index, "reason": "MALFORMED_EXCHANGE"}
                )
                continue
            request_body = raw_exchange.get("request_body")
            response_body = raw_exchange.get("response_body")
            if not _is_strict_json_tree(request_body) or not _is_strict_json_tree(
                response_body
            ):
                exclusions.append(
                    {"exchange_index": exchange_index, "reason": "MALFORMED_OPERATION"}
                )
                continue
            exchange_bytes = _serialized_size(
                {
                    "request_body": request_body,
                    "response_body": response_body,
                }
            )
            total_bytes += exchange_bytes
            if exchange_bytes > _MAX_EXCHANGE_BYTES or total_bytes > _MAX_TOTAL_BYTES:
                raise BrowserCaptureLimitExceeded(
                    "CAPTURE_LIMIT_EXCEEDED: synthetic capture body limit exceeded"
                )
            exchange = _validated_exchange(raw_exchange)
            if exchange is None:
                exclusions.append(
                    {"exchange_index": exchange_index, "reason": "MALFORMED_EXCHANGE"}
                )
                continue
            request_id = str(exchange["request_id"])
            if request_id in seen_request_ids:
                exclusions.append(
                    {"exchange_index": exchange_index, "reason": "DUPLICATE_REQUEST_ID"}
                )
                continue
            seen_request_ids.add(request_id)

            request_operations = _as_batch(exchange["request_body"])
            response_elements = _as_batch(exchange["response_body"])
            if len(request_operations) != len(response_elements):
                exclusions.append(
                    {"exchange_index": exchange_index, "reason": "BATCH_LENGTH_MISMATCH"}
                )
                continue

            for operation_index, (request_operation, response_element) in enumerate(
                zip(request_operations, response_elements, strict=True)
            ):
                base_exclusion = {
                    "exchange_index": exchange_index,
                    "operation_index": operation_index,
                }
                if type(request_operation) is not dict or type(response_element) is not dict:
                    exclusions.append({**base_exclusion, "reason": "MALFORMED_OPERATION"})
                    continue
                if not _is_strict_json_tree(request_operation) or not _is_strict_json_tree(
                    response_element
                ):
                    exclusions.append({**base_exclusion, "reason": "MALFORMED_OPERATION"})
                    continue
                if _contains_sensitive_key(request_operation) or _contains_sensitive_key(
                    response_element
                ):
                    exclusions.append({**base_exclusion, "reason": "SENSITIVE_FIELD"})
                    continue

                if _has_invalid_scope_value(request_operation) or _has_invalid_scope_value(
                    response_element
                ):
                    exclusions.append({**base_exclusion, "reason": "MIXED_PLACE_SCOPE"})
                    continue
                request_scope = _scoped_ids(request_operation)
                if not request_scope:
                    exclusions.append({**base_exclusion, "reason": "UNSCOPED_OPERATION"})
                    continue
                if len(request_scope) > 1:
                    exclusions.append({**base_exclusion, "reason": "MIXED_PLACE_SCOPE"})
                    continue
                if next(iter(request_scope)) != public_place_id:
                    exclusions.append({**base_exclusion, "reason": "OTHER_PLACE_SCOPE"})
                    continue

                response_scope = _scoped_ids(response_element)
                if len(response_scope) > 1:
                    exclusions.append({**base_exclusion, "reason": "MIXED_PLACE_SCOPE"})
                    continue
                if response_scope and next(iter(response_scope)) != public_place_id:
                    exclusions.append({**base_exclusion, "reason": "OTHER_PLACE_SCOPE"})
                    continue

                requested_operation = request_operation.get("operationName")
                sanitized_response, removed_review = _without_individual_reviews(
                    response_element,
                    allow_aggregates=requested_operation == "SyntheticReviewSummary",
                )
                if removed_review:
                    exclusions.append(
                        {**base_exclusion, "reason": "INDIVIDUAL_REVIEW_EXCLUDED"}
                    )
                operation_name = _validated_synthetic_operation(
                    request_operation,
                    sanitized_response,  # type: ignore[arg-type]
                    public_place_id,
                )
                if operation_name is None:
                    exclusions.append(
                        {**base_exclusion, "reason": "UNREGISTERED_OPERATION"}
                    )
                    continue

                sanitized_data = sanitized_response["data"]  # type: ignore[index]
                if operation_name == "SyntheticIdentity":
                    place = sanitized_data["place"]  # type: ignore[index]
                    _collect_identity(place, public_place_id, identity_values, offerings)
                    _collect_public_candidates(place, public_candidates)
                    for key in sanitized_data:  # type: ignore[union-attr]
                        if key != "place":
                            exclusions.append(
                                {**base_exclusion, "reason": "UNSCOPED_PUBLIC_CANDIDATE"}
                            )
                    _collect_score_candidates(place, score_candidates)
                else:
                    review_stats = sanitized_data["visitorReviewStats"]  # type: ignore[index]
                    _collect_aggregate_candidates(
                        {"visitorReviewStats": review_stats},
                        aggregate_candidates,
                    )
                    _collect_score_candidates(review_stats, score_candidates)

        identity: dict[str, object] = {}
        ambiguous = False
        for field, values in identity_values.items():
            unique = _deduplicated(values)
            if len(unique) > 1:
                identity[field] = ""
                ambiguous = True
            else:
                identity[field] = unique[0] if unique else ""
        identity["offerings"] = tuple(_deduplicated(offerings)[:_MAX_OFFERINGS])
        if ambiguous:
            identity = {
                "display_name": "",
                "category": "",
                "description": "",
                "address": "",
                "offerings": (),
            }
            public_candidates.clear()
            aggregate_candidates.clear()
            score_candidates.clear()
            exclusions.append({"exchange_index": -1, "reason": "AMBIGUOUS_IDENTITY"})

        return BrowserCaptureResult(
            canonical_url=canonical_url,
            public_place_id=public_place_id,
            identity=identity,
            service_news_candidates=tuple(
                _deduplicated_dicts(public_candidates)[:_MAX_PUBLIC_CANDIDATES]
            ),
            review_aggregate_candidates=tuple(
                _deduplicated_dicts(aggregate_candidates)[:_MAX_AGGREGATE_CANDIDATES]
            ),
            score_like_unknown=tuple(
                _deduplicated_dicts(score_candidates)[:_MAX_SCORE_CANDIDATES]
            ),
            excluded=tuple(exclusions),
        )


def _validated_exchange(value: Mapping[str, object]) -> dict[str, object] | None:
    if type(value) is not dict:
        return None
    if set(value) != _ALLOWED_EXCHANGE_KEYS:
        return None
    request_id = value.get("request_id")
    request_url = value.get("request_url")
    method = value.get("method")
    status = value.get("status")
    mime_type = value.get("mime_type")
    if not isinstance(request_id, str) or not request_id or len(request_id) > 200:
        return None
    if not isinstance(request_url, str) or not request_url or len(request_url) > 2048:
        return None
    if request_url != _CAPTURE_RESPONSE_URL:
        return None
    if method not in {"GET", "POST"}:
        return None
    if type(status) is not int or status < 200 or status > 299:
        return None
    if mime_type != "application/json":
        return None
    return dict(value)


def _as_batch(value: object) -> list[object]:
    if type(value) is list:
        return list(value)
    return [value]


def _is_strict_json_tree(value: object) -> bool:
    stack: list[tuple[object, int]] = [(value, 0)]
    nodes = 0
    while stack:
        current, depth = stack.pop()
        nodes += 1
        if nodes > _MAX_JSON_NODES or depth > _MAX_JSON_DEPTH:
            return False
        if current is None or type(current) in {bool, str}:
            continue
        if type(current) is int:
            if abs(current) > _MAX_SAFE_INTEGER:
                return False
            continue
        if type(current) is float:
            if not math.isfinite(current) or abs(current) > _MAX_SAFE_INTEGER:
                return False
            continue
        if type(current) is dict:
            for key, child in current.items():
                if not isinstance(key, str) or len(key) > _MAX_JSON_KEY_CHARS:
                    return False
                stack.append((child, depth + 1))
            continue
        if type(current) is list:
            stack.extend((child, depth + 1) for child in current)
            continue
        return False
    return True


def _has_invalid_scope_value(value: object) -> bool:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key == _SCOPE_KEY:
                if type(child) is not str or not child.isdigit():
                    return True
            elif _has_invalid_scope_value(child):
                return True
    elif isinstance(value, list):
        return any(_has_invalid_scope_value(child) for child in value)
    return False


def _validated_synthetic_operation(
    request_operation: Mapping[object, object],
    response_element: Mapping[object, object],
    public_place_id: str,
) -> str | None:
    if set(request_operation) != {"operationName", "variables"}:
        return None
    operation_name = request_operation.get("operationName")
    variables = request_operation.get("variables")
    if not isinstance(operation_name, str) or operation_name not in _SYNTHETIC_OPERATION_DATA_KEYS:
        return None
    if type(variables) is not dict or set(variables) != {_SCOPE_KEY}:
        return None
    if variables.get(_SCOPE_KEY) != public_place_id:
        return None
    if set(response_element) != {"data"}:
        return None
    data = response_element.get("data")
    if type(data) is not dict:
        return None
    required, allowed = _SYNTHETIC_OPERATION_DATA_KEYS[str(operation_name)]
    data_keys = set(data)
    if not required.issubset(data_keys) or not data_keys.issubset(allowed):
        return None
    if operation_name == "SyntheticIdentity":
        place = data.get("place")
        if type(place) is not dict or place.get(_SCOPE_KEY) != public_place_id:
            return None
    if operation_name == "SyntheticReviewSummary":
        review_stats = data.get("visitorReviewStats")
        if type(review_stats) is not dict or review_stats.get(_SCOPE_KEY) != public_place_id:
            return None
    return str(operation_name)


def _serialized_size(value: object) -> int:
    return len(
        json.dumps(
            value,
            ensure_ascii=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    )


def _normalized_key(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(character for character in value.casefold() if character.isalnum())


def _contains_sensitive_key(value: object) -> bool:
    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = _normalized_key(key)
            if (
                any(marker in normalized for marker in _SENSITIVE_KEY_MARKERS)
                or _contains_sensitive_key(child)
            ):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_contains_sensitive_key(item) for item in value)
    return False


def _scoped_ids(value: object) -> set[str]:
    found: set[str] = set()
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key == _SCOPE_KEY and type(child) is str:
                if child.isdigit():
                    found.add(child)
            else:
                found.update(_scoped_ids(child))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.update(_scoped_ids(item))
    return found


def _is_individual_review_key(key: object) -> bool:
    normalized = _normalized_key(key)
    if normalized in _PERSONAL_CONTENT_KEYS:
        return True
    if "visitorreviewphoto" in normalized:
        return True
    if "review" not in normalized:
        return False
    return normalized not in _REVIEW_AGGREGATE_KEYS


def _without_individual_reviews(
    value: object,
    *,
    allow_aggregates: bool,
    _inside_review_aggregate: bool = False,
) -> tuple[object, bool]:
    removed = False
    if isinstance(value, Mapping):
        if _inside_review_aggregate and any(
            _normalized_key(key) in _PERSONAL_CONTENT_KEYS
            or _is_individual_review_key(key)
            for key in value
        ):
            return {}, True
        clean: dict[object, object] = {}
        for key, child in value.items():
            normalized = _normalized_key(key)
            if (
                _is_individual_review_key(key)
                or (
                    "review" in normalized
                    and (not allow_aggregates or normalized not in _REVIEW_AGGREGATE_KEYS)
                )
                or (
                    _inside_review_aggregate
                    and normalized in _REVIEW_ITEM_CONTAINER_KEYS
                )
            ):
                removed = True
                continue
            sanitized, child_removed = _without_individual_reviews(
                child,
                allow_aggregates=allow_aggregates,
                _inside_review_aggregate=(
                    _inside_review_aggregate
                    or (allow_aggregates and normalized in _REVIEW_AGGREGATE_KEYS)
                ),
            )
            removed = removed or child_removed
            clean[key] = sanitized
        return clean, removed
    if isinstance(value, list):
        clean_list: list[object] = []
        for child in value:
            sanitized, child_removed = _without_individual_reviews(
                child,
                allow_aggregates=allow_aggregates,
                _inside_review_aggregate=_inside_review_aggregate,
            )
            removed = removed or child_removed
            clean_list.append(sanitized)
        return clean_list, removed
    return value, False


def _first_direct_text(value: Mapping[object, object], keys: frozenset[str]) -> str:
    for key, child in value.items():
        if _normalized_key(key) in keys:
            cleaned = _bounded_text(child)
            if cleaned:
                return cleaned
    return ""


def _all_direct_texts(value: Mapping[object, object], keys: frozenset[str]) -> list[str]:
    values: list[str] = []
    for key, child in value.items():
        if _normalized_key(key) not in keys:
            continue
        cleaned = _bounded_text(child)
        if cleaned:
            values.append(cleaned)
    return values


def _collect_identity(
    value: object,
    public_place_id: str,
    fields: dict[str, list[str]],
    offerings: list[str],
) -> None:
    if not isinstance(value, Mapping):
        return
    direct_place_id = next(
        (
            child
            for key, child in value.items()
            if key == _SCOPE_KEY and type(child) is str
        ),
        "",
    )
    if direct_place_id != public_place_id:
        return
    fields["display_name"].extend(_all_direct_texts(value, _IDENTITY_NAME_KEYS))
    fields["category"].extend(_all_direct_texts(value, _IDENTITY_CATEGORY_KEYS))
    fields["description"].extend(_all_direct_texts(value, _IDENTITY_DESCRIPTION_KEYS))
    fields["address"].extend(_all_direct_texts(value, _IDENTITY_ADDRESS_KEYS))
    for key, child in value.items():
        if _normalized_key(key) in _OFFERING_CONTAINERS:
            offerings.extend(_labels_from_value(child))


def _labels_from_value(value: object) -> list[str]:
    labels: list[str] = []
    if isinstance(value, str):
        cleaned = _bounded_text(value)
        if cleaned:
            labels.append(cleaned)
    elif isinstance(value, Mapping):
        direct = _first_direct_text(value, frozenset(("name", "title", "label")))
        if direct:
            labels.append(direct)
    elif isinstance(value, list):
        for item in value:
            labels.extend(_labels_from_value(item))
    return labels


def _collect_public_candidates(value: object, output: list[dict[str, object]]) -> None:
    if not isinstance(value, Mapping):
        return
    for parent_key, child in value.items():
        container = _normalized_key(parent_key)
        if container not in _PUBLIC_CANDIDATE_CONTAINERS:
            continue
        items = child if isinstance(child, list) else [child]
        for candidate in items:
            labels = _labels_from_value(candidate)
            if not labels:
                continue
            output.append(
                {
                    "kind": container.upper(),
                    "label": labels[0],
                    "source_class": "BUSINESS_PROVIDED_CANDIDATE",
                }
            )


def _is_review_aggregate_container(parent_key: str) -> bool:
    return _normalized_key(parent_key) in _REVIEW_AGGREGATE_KEYS


def _collect_aggregate_candidates(value: object, output: list[dict[str, object]]) -> None:
    if not isinstance(value, Mapping):
        return
    for parent_key, candidate in value.items():
        if not _is_review_aggregate_container(parent_key):
            continue
        if not isinstance(candidate, Mapping):
            continue
        _collect_aggregate_labels(candidate, output)
        analysis = candidate.get("analysis")
        if isinstance(analysis, Mapping):
            _collect_aggregate_labels(analysis, output)


def _collect_aggregate_labels(value: object, output: list[dict[str, object]]) -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if _normalized_key(key) in _AGGREGATE_LABEL_CONTAINERS:
                for item in child if isinstance(child, list) else [child]:
                    if not isinstance(item, Mapping):
                        continue
                    label = _first_direct_text(item, frozenset(("label", "name", "keyword")))
                    if not label:
                        continue
                    count_value = next(
                        (
                            candidate
                            for candidate_key, candidate in item.items()
                            if _normalized_key(candidate_key) in {"count", "total"}
                        ),
                        None,
                    )
                    count = count_value if type(count_value) is int and count_value >= 0 else None
                    output.append(
                        {
                            "label": label,
                            "count": count,
                            "source_class": "REVIEW_AGGREGATE",
                        }
                    )



def _collect_score_candidates(value: object, output: list[dict[str, object]]) -> None:
    if not isinstance(value, Mapping):
        return
    for key, child in value.items():
        normalized = _normalized_key(key)
        if any(part in normalized for part in _SCORE_KEY_PARTS) and _safe_number(child):
            kind = next(part.upper() for part in _SCORE_KEY_PARTS if part in normalized)
            output.append(
                {
                    "kind": kind,
                    "value": child,
                    "source_class": "SCORE_LIKE_UNKNOWN",
                }
            )


def _safe_number(value: object) -> bool:
    if type(value) is int:
        return abs(value) <= _MAX_SAFE_INTEGER
    if type(value) is float:
        return math.isfinite(value) and abs(value) <= _MAX_SAFE_INTEGER
    return False


def _bounded_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > _MAX_TEXT_CHARS:
        return ""
    return cleaned


def _deduplicated(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _deduplicated_dicts(
    values: Iterable[dict[str, object]],
) -> list[dict[str, object]]:
    output: list[dict[str, object]] = []
    seen: set[str] = set()
    for value in values:
        marker = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if marker in seen:
            continue
        seen.add(marker)
        output.append(value)
    return output


class BrowserNetworkResearchService:
    """Adapt a capture adapter to the existing owner-confirmation UI schema."""

    def __init__(
        self,
        *,
        adapter: object | None = None,
        extractor: BrowserNetworkExtractor | None = None,
    ) -> None:
        self._adapter = adapter or DisabledBrowserCaptureAdapter()
        self._extractor = extractor or BrowserNetworkExtractor()

    def research(self, url: str) -> dict[str, object]:
        canonical_url = canonical_browser_capture_url(url)
        if (
            getattr(self._adapter, "live_capture_enabled", False) is not False
            or getattr(self._adapter, "synthetic_only", False) is not True
        ):
            raise BrowserCaptureDisabled(
                "CAPTURE_DISABLED: only explicitly synthetic adapters are allowed in V1"
            )
        capture = getattr(self._adapter, "capture", None)
        if not callable(capture):
            raise BrowserCaptureDisabled("browser capture adapter is unavailable")
        exchanges = capture(canonical_url)
        result = self._extractor.extract(canonical_url, exchanges)
        identity = result.identity
        service_labels = (
            str(candidate["label"])
            for candidate in result.service_news_candidates
            if candidate.get("kind") in {"SERVICE", "SERVICES"}
        )
        offerings = _deduplicated((*identity["offerings"], *service_labels))[:20]
        identity_preview = {
            "public_place_id": result.public_place_id,
            "canonical_url": result.canonical_url,
            "observed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "display_name": identity["display_name"],
            "category": identity["category"],
            "description": identity["description"],
            "address": identity["address"],
            "offerings": offerings,
            "source_claims": [],
            "identity_keywords": [],
            "tone": "담백하고 친근하게",
            "status": "OWNER_CONFIRMATION_REQUIRED",
        }
        return {
            "identity": identity_preview,
            "capture_summary": result.to_dict(),
        }
