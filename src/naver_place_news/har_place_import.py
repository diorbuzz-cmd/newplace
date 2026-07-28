from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from .browser_capture import InvalidBrowserCaptureUrl, canonical_browser_capture_url


HAR_PLACE_IMPORT_CONTRACT_VERSION = "HAR_PLACE_IDENTITY_IMPORT_V1"
MAX_HAR_IMPORT_BYTES = 64 * 1024 * 1024
_MAX_HAR_ENTRIES = 10_000
_MAX_RESPONSE_TEXT_CHARS = 32 * 1024 * 1024
_REFINED_BUSINESS_PATH_RE = re.compile(r"/api/refined-businesses/place-seq/([0-9]+)")


class InvalidHarInput(ValueError):
    pass


class HarImportLimitExceeded(InvalidHarInput):
    pass


class HarScopeMismatch(InvalidHarInput):
    pass


class AmbiguousHarIdentity(InvalidHarInput):
    pass


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant: {value}")


def _reject_duplicate_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json_loads(text: str) -> object:
    try:
        return json.loads(
            text,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_reject_duplicate_object,
        )
    except (ValueError, json.JSONDecodeError, RecursionError) as exc:
        raise InvalidHarInput("HAR contains invalid JSON") from exc


def _now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_text(value: object, *, max_length: int) -> str:
    if type(value) is not str:
        return ""
    if any(ord(character) < 0x20 and character not in "\t\n\r" for character in value):
        return ""
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > max_length:
        return ""
    return cleaned


def _unique_direct_text(
    source: dict[str, object],
    aliases: tuple[str, ...],
    *,
    max_length: int,
    field: str,
) -> str:
    values: list[str] = []
    for alias in aliases:
        text = _clean_text(source.get(alias), max_length=max_length)
        if text and text not in values:
            values.append(text)
    if len(values) > 1:
        raise AmbiguousHarIdentity(f"AMBIGUOUS_IDENTITY: conflicting {field} aliases")
    return values[0] if values else ""


def _preferred_text(
    source: dict[str, object],
    aliases: tuple[str, ...],
    *,
    max_length: int,
    field: str,
) -> str:
    return _unique_direct_text(source, aliases, max_length=max_length, field=field)


def _public_place_id(canonical_url: str) -> str:
    match = re.fullmatch(r"/p/entry/place/([0-9]+)", urlsplit(canonical_url).path)
    if match is None:
        raise InvalidBrowserCaptureUrl("Place URL has no exact public Place ID")
    return match.group(1)


def _decode_response_json(entry: dict[str, object]) -> object | None:
    response = entry.get("response")
    if type(response) is not dict or response.get("status") != 200:
        return None
    content = response.get("content")
    if type(content) is not dict:
        return None
    mime_type = content.get("mimeType")
    if type(mime_type) is not str or mime_type.split(";", 1)[0].strip().casefold() not in {
        "application/json",
        "application/graphql-response+json",
    }:
        return None
    text = content.get("text")
    if type(text) is not str or len(text) > _MAX_RESPONSE_TEXT_CHARS:
        return None
    encoding = content.get("encoding")
    if encoding is not None:
        if encoding != "base64":
            return None
        try:
            text = base64.b64decode(text, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
        if len(text) > _MAX_RESPONSE_TEXT_CHARS:
            return None
    return _json_loads(text)


def _approved_refined_business_scope(entry: dict[str, object]) -> str | None:
    request = entry.get("request")
    if type(request) is not dict or request.get("method") != "GET":
        return None
    raw_url = request.get("url")
    if type(raw_url) is not str or any(ord(character) <= 0x20 or ord(character) == 0x7F for character in raw_url):
        return None
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.hostname != "new.smartplace.naver.com"
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return None
    match = _REFINED_BUSINESS_PATH_RE.fullmatch(parsed.path)
    return match.group(1) if match is not None else None


def _extract_offerings(
    business: dict[str, object],
    response_root: dict[str, object],
    *,
    business_id: str,
    public_place_id: str,
) -> list[str]:
    values: list[str] = []

    def add(value: object) -> None:
        text = _clean_text(value, max_length=200)
        if text and text not in values and len(values) < 100:
            values.append(text)

    detail = business.get("detail")
    if type(detail) is dict:
        prices = detail.get("prices")
        if type(prices) is list:
            for item in prices[:200]:
                if type(item) is dict:
                    add(item.get("name"))
        services = detail.get("services")
        if type(services) is list:
            for item in services[:200]:
                if type(item) is str:
                    add(item)
                elif type(item) is dict:
                    add(
                        _unique_direct_text(
                            item,
                            ("name", "label", "serviceName"),
                            max_length=200,
                            field="service",
                        )
                    )

    booking_businesses = response_root.get("bookingBusinesses")
    if type(booking_businesses) is list:
        for item in booking_businesses[:200]:
            if (
                type(item) is dict
                and item.get("placeSeq") == business_id
                and item.get("placeId") == public_place_id
            ):
                add(item.get("serviceName"))
    return values


def _extract_target_identity(
    response_root: dict[str, object],
    *,
    business_id: str,
    public_place_id: str,
) -> dict[str, object] | None:
    if response_root.get("placeSeq") != business_id:
        return None
    business = response_root.get("smartplaceBusiness")
    if type(business) is not dict or business.get("id") != public_place_id:
        return None

    display_name = _unique_direct_text(
        business,
        ("name", "displayName", "businessName"),
        max_length=200,
        field="display_name",
    )
    category = _unique_direct_text(
        business,
        ("categoryAlias", "categoryName"),
        max_length=300,
        field="category",
    )
    if not category:
        category = _preferred_text(
            business,
            ("rootCategory",),
            max_length=300,
            field="root_category",
        )
    if not category:
        category_path = _preferred_text(
            business,
            ("categoryPath",),
            max_length=500,
            field="category_path",
        )
        if category_path:
            category = re.split(r"\s*[>,/]\s*", category_path)[-1]

    description = _unique_direct_text(
        business,
        ("description", "businessDescription", "introduction"),
        max_length=4_000,
        field="description",
    )
    address = _preferred_text(
        business,
        ("fullAddress",),
        max_length=500,
        field="full_address",
    )
    if not address:
        address = _preferred_text(
            business,
            ("roadAddress",),
            max_length=500,
            field="road_address",
        )
    offerings = _extract_offerings(
        business,
        response_root,
        business_id=business_id,
        public_place_id=public_place_id,
    )
    return {
        "display_name": display_name,
        "category": category,
        "description": description,
        "address": address,
        "offerings": offerings,
    }


def _merge_identity_candidates(candidates: list[dict[str, object]]) -> dict[str, object]:
    merged: dict[str, object] = {}
    for field in ("display_name", "category", "description", "address"):
        values: list[str] = []
        for candidate in candidates:
            value = candidate[field]
            if type(value) is str and value and value not in values:
                values.append(value)
        if len(values) > 1:
            raise AmbiguousHarIdentity(f"AMBIGUOUS_IDENTITY: conflicting {field} values")
        merged[field] = values[0] if values else ""

    offerings: list[str] = []
    for candidate in candidates:
        values = candidate["offerings"]
        if type(values) is list:
            for value in values:
                if type(value) is str and value not in offerings and len(offerings) < 100:
                    offerings.append(value)
    merged["offerings"] = offerings
    return merged


class HarPlaceImportService:
    def __init__(self, *, now: Callable[[], str] | None = None) -> None:
        self._now = now or _now_utc

    def research(self, place_url: str, raw_har: bytes) -> dict[str, object]:
        canonical_url = canonical_browser_capture_url(place_url)
        public_place_id = _public_place_id(canonical_url)
        if type(raw_har) is not bytes or not raw_har:
            raise InvalidHarInput("HAR body must be non-empty bytes")
        if len(raw_har) > MAX_HAR_IMPORT_BYTES:
            raise HarImportLimitExceeded("HAR_LIMIT_EXCEEDED")
        try:
            text = raw_har.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidHarInput("HAR must be UTF-8 JSON") from exc
        document = _json_loads(text)
        if type(document) is not dict or type(document.get("log")) is not dict:
            raise InvalidHarInput("HAR must contain a log object")
        entries = document["log"].get("entries")
        if type(entries) is not list:
            raise InvalidHarInput("HAR log entries must be a list")
        if len(entries) > _MAX_HAR_ENTRIES:
            raise HarImportLimitExceeded("HAR entry count exceeds the limit")

        excluded_counts = {
            "MALFORMED_ENTRY": 0,
            "UNAPPROVED_EXCHANGE": 0,
            "NON_SUCCESS_RESPONSE": 0,
            "OTHER_PLACE_SCOPE": 0,
            "OFFERING_LIMIT_TRUNCATED": 0,
        }
        candidates: list[dict[str, object]] = []
        for entry in entries:
            if type(entry) is not dict:
                excluded_counts["MALFORMED_ENTRY"] += 1
                continue
            response = entry.get("response")
            if type(response) is not dict or response.get("status") != 200:
                excluded_counts["NON_SUCCESS_RESPONSE"] += 1
                continue
            business_id = _approved_refined_business_scope(entry)
            if business_id is None:
                excluded_counts["UNAPPROVED_EXCHANGE"] += 1
                continue
            response_body = _decode_response_json(entry)
            if type(response_body) is not dict:
                excluded_counts["MALFORMED_ENTRY"] += 1
                continue
            candidate = _extract_target_identity(
                response_body,
                business_id=business_id,
                public_place_id=public_place_id,
            )
            if candidate is None:
                excluded_counts["OTHER_PLACE_SCOPE"] += 1
                continue
            candidates.append(candidate)

        if not candidates:
            raise HarScopeMismatch("HAR_SCOPE_MISMATCH: no exact Place ID mapping response")
        identity_values = _merge_identity_candidates(candidates)
        offerings = identity_values["offerings"]
        if type(offerings) is not list:
            raise InvalidHarInput("offerings must be a list")
        display_name = identity_values["display_name"]
        if type(display_name) is str and display_name:
            offerings = [value for value in offerings if value != display_name]
        if len(offerings) > 20:
            excluded_counts["OFFERING_LIMIT_TRUNCATED"] = len(offerings) - 20
            offerings = offerings[:20]
        identity_values["offerings"] = offerings
        category = identity_values["category"]
        keywords = []
        if type(category) is str and category:
            keywords.append(category)
        keywords.extend(value for value in offerings if value not in keywords)
        keywords = keywords[:5]

        identity = {
            "public_place_id": public_place_id,
            "canonical_url": canonical_url,
            "observed_at_utc": self._now(),
            **identity_values,
            "source_claims": [],
            "identity_keywords": keywords,
            "tone": "담백하고 친근하게",
            "status": "OWNER_CONFIRMATION_REQUIRED",
        }
        return {
            "identity": identity,
            "import_summary": {
                "contract_version": HAR_PLACE_IMPORT_CONTRACT_VERSION,
                "status": "OWNER_CONFIRMATION_REQUIRED",
                "mapping_status": "EXACT_RESPONSE_PLACE_ID_MAPPING",
                "target_scoped_response_count": len(candidates),
                "excluded_counts": excluded_counts,
                "retention": {
                    "raw_har_persisted": False,
                    "raw_request_persisted": False,
                    "raw_response_persisted": False,
                },
            },
        }
