from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import socket
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPSConnection
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)


_ALLOWED_HOSTS = frozenset(("m.place.naver.com", "place.naver.com", "map.naver.com", "pcmap.place.naver.com"))
_ALLOWED_PLACE_KINDS = frozenset(
    ("place", "restaurant", "cafe", "hospital", "hairshop", "accommodation", "attraction")
)
_LOCAL_BUSINESS_TYPES = frozenset(
    (
        "LocalBusiness",
        "FoodEstablishment",
        "Restaurant",
        "CafeOrCoffeeShop",
        "Store",
        "MedicalBusiness",
        "Hospital",
        "Dentist",
        "Physician",
        "HealthAndBeautyBusiness",
        "HairSalon",
        "LodgingBusiness",
        "TouristAttraction",
    )
)
_MAX_HTML_CHARS = 2_000_000
_MAX_RESPONSE_BYTES = 2_000_000
_MAX_CLAIM_CHARS = 500
_MAX_OFFERINGS = 20
_MAX_IDENTITY_KEYWORD_CHARS = 50
_MAX_JSON_LD_DOCUMENTS = 20
_MAX_JSON_LD_CHARS = 500_000
_MAX_JSON_LD_NODES = 1_000
_MAX_MENU_DEPTH = 20
_MAX_VISIBLE_TEXT_CHARS = 50_000
_VISIBLE_TEXT_LABELS = {
    "description": frozenset(("업체 소개", "소개", "매장 소개", "가게 소개", "정보")),
    "address": frozenset(("주소", "도로명 주소", "지번 주소", "위치")),
    "offerings": frozenset(("메뉴", "메뉴판", "대표메뉴", "상품", "상품·서비스", "상품/서비스", "서비스")),
}
_VISIBLE_TEXT_STOP_LABELS = frozenset(
    (
        "홈",
        "소식",
        "리뷰",
        "방문자리뷰",
        "블로그리뷰",
        "사진",
        "지도",
        "주변",
        "예약",
        "문의",
        "영업시간",
        "운영시간",
        "전화번호",
        "쿠폰",
        "알림",
    )
)


def _is_disallowed_automatic_fetch_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
    except (ValueError, UnicodeError):
        return False
    if hostname != "map.naver.com":
        return False
    path = parsed.path
    path_segments = path.split("/")
    has_dot_segment = any(segment in (".", "..") for segment in path_segments)
    has_repeated_separator = "" in path_segments[1:-1]
    if "%" in path or "\\" in path or has_dot_segment or has_repeated_separator:
        return True
    return path == "/p/entry" or path.startswith("/p/entry/")


class InvalidPublicPlaceUrl(ValueError):
    pass


class RedirectNotAllowed(InvalidPublicPlaceUrl):
    pass


class PublicPageUnavailable(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class SourceClaim:
    field: str
    text: str
    source_url: str
    evidence_type: str = "PUBLIC_PAGE"

    def to_dict(self) -> dict[str, str]:
        return {
            "claim_id": claim_id_for(self.field, self.text, self.source_url, self.evidence_type),
            "field": self.field,
            "text": self.text,
            "source_url": self.source_url,
            "evidence_type": self.evidence_type,
        }


def claim_id_for(
    field: str,
    text: str,
    source_url: str,
    evidence_type: str = "PUBLIC_PAGE",
) -> str:
    if evidence_type == "PUBLIC_PAGE":
        parts = ("naver-place-news:source-claim", "v1", field, text, source_url)
    elif evidence_type == "OWNER_FACTS":
        parts = ("naver-place-news:owner-facts-claim", "v1", field, text, source_url)
    else:
        raise ValueError("claim evidence_type is invalid")
    payload = bytearray()
    for part in parts:
        encoded = part.encode("utf-8")
        payload.extend(len(encoded).to_bytes(4, "big"))
        payload.extend(encoded)
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class StoreIdentityPreview:
    public_place_id: str | None
    canonical_url: str
    observed_at_utc: str
    display_name: str
    category: str
    description: str
    address: str
    visitor_review_count: int | None
    blog_review_count: int | None
    offerings: tuple[str, ...]
    source_claims: tuple[SourceClaim, ...]
    identity_keywords: tuple[str, ...]
    amenities: tuple[str, ...]
    tone: str
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "public_place_id": self.public_place_id,
            "canonical_url": self.canonical_url,
            "observed_at_utc": self.observed_at_utc,
            "display_name": self.display_name,
            "category": self.category,
            "description": self.description,
            "address": self.address,
            "visitor_review_count": self.visitor_review_count,
            "blog_review_count": self.blog_review_count,
            "offerings": list(self.offerings),
            "source_claims": [claim.to_dict() for claim in self.source_claims],
            "identity_keywords": list(self.identity_keywords),
            "amenities": list(self.amenities),
            "tone": self.tone,
            "status": self.status,
        }


@dataclass(frozen=True, slots=True)
class FetchedPage:
    html: str
    final_url: str


class _PlaceRedirectHandler(HTTPRedirectHandler):
    def __init__(self, resolver: Callable[[str], tuple[str, ...]], max_redirects: int = 3):
        super().__init__()
        self.resolver = resolver
        self.max_redirects = max_redirects
        self.redirects = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.redirects += 1
        if self.redirects > self.max_redirects:
            raise PublicPageUnavailable("too many redirects")
        resolved_url = urljoin(req.full_url, newurl)
        if _is_disallowed_automatic_fetch_url(resolved_url):
            raise RedirectNotAllowed("automatic fetch is not permitted for this route")
        try:
            _validate_resolved_public_url(resolved_url, self.resolver)
        except InvalidPublicPlaceUrl as exc:
            raise RedirectNotAllowed("redirect left the public place allowlist") from exc
        return super().redirect_request(req, fp, code, msg, headers, resolved_url)


class _PinnedHTTPSConnection(HTTPSConnection):
    def __init__(self, host: str, *, pinned_addresses: tuple[str, ...], **kwargs):
        self._pinned_addresses = pinned_addresses
        super().__init__(host, **kwargs)

    def connect(self) -> None:
        last_error: OSError | None = None
        raw_socket = None
        for address in self._pinned_addresses:
            try:
                raw_socket = socket.create_connection(
                    (address, self.port),
                    self.timeout,
                    self.source_address,
                )
                break
            except OSError as exc:
                last_error = exc
        if raw_socket is None:
            raise PublicPageUnavailable("validated public addresses are unreachable") from last_error
        self.sock = raw_socket
        server_hostname = self.host
        if self._tunnel_host:
            self._tunnel()
            server_hostname = self._tunnel_host
        self.sock = self._context.wrap_socket(self.sock, server_hostname=server_hostname)


class _PinnedHTTPSHandler(HTTPSHandler):
    def __init__(self, resolver: Callable[[str], tuple[str, ...]]):
        super().__init__()
        self.resolver = resolver

    def https_open(self, req):
        safe_url = validate_public_place_url(req.full_url)
        if _is_disallowed_automatic_fetch_url(safe_url):
            raise PublicPageUnavailable("automatic fetch is not permitted for this route")
        hostname = urlsplit(safe_url).hostname
        if hostname is None:
            raise InvalidPublicPlaceUrl("public place URL has no hostname")
        addresses = _validated_public_addresses(hostname, self.resolver)

        def connection_factory(host: str, **kwargs):
            return _PinnedHTTPSConnection(host, pinned_addresses=addresses, **kwargs)

        return self.do_open(
            connection_factory,
            req,
            context=self._context,
            check_hostname=self._check_hostname,
        )


def _build_public_opener(resolver: Callable[[str], tuple[str, ...]]):
    return build_opener(
        ProxyHandler({}),
        _PlaceRedirectHandler(resolver),
        _PinnedHTTPSHandler(resolver),
    )


class PublicPlaceFetcher:
    def __init__(
        self,
        *,
        timeout_seconds: float = 5.0,
        opener_factory: Callable[..., object] = build_opener,
        resolver: Callable[[str], tuple[str, ...]] | None = None,
    ):
        self.timeout_seconds = timeout_seconds
        self.opener_factory = opener_factory
        self.resolver = resolver or _resolve_host

    def fetch(self, url: str) -> FetchedPage:
        validated_url = validate_public_place_url(url)
        if _is_disallowed_automatic_fetch_url(validated_url):
            raise PublicPageUnavailable("automatic fetch is not permitted for this route")
        safe_url = _validate_resolved_public_url(validated_url, self.resolver)
        if self.opener_factory is build_opener:
            opener = _build_public_opener(self.resolver)
        else:
            opener = self.opener_factory(_PlaceRedirectHandler(self.resolver))
        request = Request(
            safe_url,
            headers={
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36",
            },
            method="GET",
        )
        try:
            response = opener.open(request, timeout=self.timeout_seconds)  # type: ignore[attr-defined]
            with response:
                try:
                    resolved_final_url = _validate_resolved_public_url(response.geturl(), self.resolver)
                except InvalidPublicPlaceUrl as exc:
                    raise RedirectNotAllowed("final URL left the public place allowlist") from exc
                final_url = canonical_public_place_url(resolved_final_url)
                content_type = response.headers.get_content_type()
                if content_type not in {"text/html", "application/xhtml+xml"}:
                    raise PublicPageUnavailable("public page did not return HTML")
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except InvalidPublicPlaceUrl:
            raise
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise PublicPageUnavailable("public page is unavailable") from exc
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise PublicPageUnavailable("public page response is too large")
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            html = raw.decode(charset)
        except (LookupError, UnicodeDecodeError) as exc:
            raise PublicPageUnavailable("public page encoding is unsupported") from exc
        return FetchedPage(html, final_url)


class StoreResearchService:
    def __init__(self, fetcher: PublicPlaceFetcher | None = None, api_runtime: object | None = None):
        self.fetcher = fetcher or PublicPlaceFetcher()
        self.api_runtime = api_runtime

    def research(self, url: str) -> dict[str, object]:
        safe_url = validate_public_place_url(url)
        if self.api_runtime is not None:
            research = getattr(self.api_runtime, "research")
            try:
                result = research(safe_url)
            except Exception as exc:
                if not _is_registered_runtime_unavailable(exc):
                    raise
                return self._public_html_or_owner_confirmation_result(safe_url, allow_pcmap_fallback=True)
            if type(result) is not dict:
                raise ValueError("registered API runtime returned an invalid result")
            return self._enrich_registered_result_with_public_html(safe_url, result)
        return self._public_html_or_owner_confirmation_result(safe_url)

    def _public_html_or_owner_confirmation_result(
        self, safe_url: str, *, allow_pcmap_fallback: bool = False
    ) -> dict[str, object]:
        observed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if _is_disallowed_automatic_fetch_url(safe_url):
            canonical_url = canonical_public_place_url(safe_url)
            public_place_id = extract_public_place_id(canonical_url)
            if allow_pcmap_fallback and public_place_id is not None:
                try:
                    page = self.fetcher.fetch(_pcmap_home_url(public_place_id))
                    return extract_store_identity(page.html, page.final_url, observed_at).to_dict()
                except (InvalidPublicPlaceUrl, PublicPageUnavailable, ValueError):
                    pass
            return extract_store_identity("", canonical_url, observed_at).to_dict()
        page = self.fetcher.fetch(safe_url)
        return extract_store_identity(page.html, page.final_url, observed_at).to_dict()

    def research_visible_text(self, url: str, visible_text: str) -> dict[str, object]:
        observed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return extract_store_identity_from_visible_text(visible_text, url, observed_at).to_dict()

    def _enrich_registered_result_with_public_html(self, source_url: str, result: dict[str, object]) -> dict[str, object]:
        if not _needs_public_html_enrichment(result):
            return _without_image_fields(result)
        public_place_id = result.get("public_place_id")
        observed_at = result.get("observed_at_utc")
        if type(public_place_id) is not str or not public_place_id.isdigit() or type(observed_at) is not str:
            return result
        try:
            page = self.fetcher.fetch(_pcmap_home_url(public_place_id))
            public_identity = extract_store_identity(page.html, page.final_url, observed_at).to_dict()
        except (InvalidPublicPlaceUrl, PublicPageUnavailable, ValueError):
            return _without_image_fields(result)
        enriched = dict(result)
        for key in ("display_name", "category", "description", "address"):
            if not enriched.get(key) and public_identity.get(key):
                enriched[key] = public_identity[key]
        for key in ("visitor_review_count", "blog_review_count"):
            if _missing_count(enriched, key) and not _missing_count(public_identity, key):
                enriched[key] = public_identity[key]
        if not enriched.get("amenities") and public_identity.get("amenities"):
            enriched["amenities"] = public_identity["amenities"]
        if not enriched.get("offerings") and public_identity.get("offerings"):
            enriched["offerings"] = public_identity["offerings"]
        enriched["source_claims"] = _merge_claim_dicts(enriched.get("source_claims"), public_identity.get("source_claims"))
        category = enriched.get("category") if type(enriched.get("category")) is str else ""
        offerings = enriched.get("offerings") if type(enriched.get("offerings")) is list else []
        existing_keywords = enriched.get("identity_keywords") if type(enriched.get("identity_keywords")) is list else []
        enriched["identity_keywords"] = list(
            _dedupe(
                tuple(
                    item
                    for item in (category, *offerings, *existing_keywords)
                    if type(item) is str and len(item) <= _MAX_IDENTITY_KEYWORD_CHARS
                )
            )[:5]
        )
        if enriched.get("display_name") and enriched.get("category"):
            enriched["status"] = "NEEDS_CONFIRMATION"
        return _without_image_fields(enriched)


def _without_image_fields(result: dict[str, object]) -> dict[str, object]:
    cleaned = dict(result)
    cleaned.pop("thumbnail_url", None)
    return cleaned


def _is_registered_runtime_unavailable(exc: Exception) -> bool:
    try:
        from .registered_place_api_runtime import RegisteredPlaceApiRuntimeError
    except ImportError:
        return False
    return isinstance(exc, RegisteredPlaceApiRuntimeError)


class _MetadataParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.json_ld: list[str] = []
        self._json_buffer: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name.casefold(): value for name, value in attrs if value is not None}
        if tag.casefold() == "meta":
            key = values.get("property") or values.get("name")
            content = values.get("content")
            if key and content and key.casefold() not in self.meta:
                self.meta[key.casefold()] = _clean_text(content)
        if tag.casefold() == "script" and values.get("type", "").casefold() == "application/ld+json":
            self._json_buffer = []

    def handle_data(self, data: str) -> None:
        if self._json_buffer is not None:
            self._json_buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "script" and self._json_buffer is not None:
            self.json_ld.append("".join(self._json_buffer))
            self._json_buffer = None


def validate_public_place_url(url: str) -> str:
    if type(url) is not str or not url or url != url.strip() or len(url) > 2048:
        raise InvalidPublicPlaceUrl("invalid public place URL")
    if not url.isascii():
        raise InvalidPublicPlaceUrl("public place URL must use ASCII or percent-encoding")
    if any(ord(character) <= 32 or ord(character) == 127 for character in url) or "\\" in url:
        raise InvalidPublicPlaceUrl("control characters, spaces, and backslashes are not allowed")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        username = parsed.username
        password = parsed.password
        port = parsed.port
    except (ValueError, UnicodeError) as exc:
        raise InvalidPublicPlaceUrl("invalid public place URL") from exc
    if parsed.scheme.casefold() != "https" or hostname is None:
        raise InvalidPublicPlaceUrl("public place URL must use HTTPS")
    if username is not None or password is not None:
        raise InvalidPublicPlaceUrl("credentials are not allowed in public place URL")
    if port not in (None, 443):
        raise InvalidPublicPlaceUrl("custom ports are not allowed")
    if hostname.casefold() not in _ALLOWED_HOSTS:
        raise InvalidPublicPlaceUrl("host is not an allowed public place host")
    if parsed.fragment:
        raise InvalidPublicPlaceUrl("fragments are not allowed")
    return url


def canonical_public_place_url(url: str) -> str:
    validated = validate_public_place_url(url)
    parsed = urlsplit(validated)
    return urlunsplit(("https", parsed.hostname or "", parsed.path or "/", "", ""))


def _resolve_host(hostname: str) -> tuple[str, ...]:
    try:
        records = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise PublicPageUnavailable("public place host could not be resolved") from exc
    return tuple(dict.fromkeys(record[4][0] for record in records))


def _validated_public_addresses(
    hostname: str,
    resolver: Callable[[str], tuple[str, ...]],
) -> tuple[str, ...]:
    try:
        addresses = resolver(hostname)
    except PublicPageUnavailable:
        raise
    except OSError as exc:
        raise PublicPageUnavailable("public place host could not be resolved") from exc
    if not addresses:
        raise PublicPageUnavailable("public place host has no resolved address")
    for address in addresses:
        try:
            resolved = ipaddress.ip_address(address)
        except ValueError as exc:
            raise PublicPageUnavailable("public place host returned an invalid address") from exc
        if not resolved.is_global:
            raise InvalidPublicPlaceUrl("public place host resolved to a non-public address")
    return addresses


def _validate_resolved_public_url(
    url: str,
    resolver: Callable[[str], tuple[str, ...]],
) -> str:
    safe_url = validate_public_place_url(url)
    hostname = urlsplit(safe_url).hostname
    if hostname is None:
        raise InvalidPublicPlaceUrl("public place URL has no hostname")
    _validated_public_addresses(hostname, resolver)
    return safe_url


def extract_public_place_id(url: str) -> str | None:
    validate_public_place_url(url)
    parts = [part for part in urlsplit(url).path.split("/") if part]
    for index, part in enumerate(parts[:-1]):
        if part.casefold() in _ALLOWED_PLACE_KINDS and parts[index + 1].isdigit():
            return parts[index + 1]
    return None


def _pcmap_home_url(public_place_id: str) -> str:
    if type(public_place_id) is not str or not public_place_id.isdigit():
        raise InvalidPublicPlaceUrl("public Place ID is required")
    return f"https://pcmap.place.naver.com/restaurant/{public_place_id}/home"


def _needs_public_html_enrichment(result: dict[str, object]) -> bool:
    return any(not result.get(key) for key in ("display_name", "category", "description", "address")) or not result.get("amenities")


def _missing_count(result: dict[str, object], key: str) -> bool:
    value = result.get(key)
    return type(value) is not int or value < 0


def _merge_claim_dicts(first: object, second: object) -> list[dict[str, object]]:
    merged: list[dict[str, object]] = []
    seen: set[tuple[object, object, object, object]] = set()
    for claims in (first, second):
        if type(claims) is not list:
            continue
        for claim in claims:
            if type(claim) is not dict:
                continue
            key = (
                claim.get("field"),
                claim.get("text"),
                claim.get("source_url"),
                claim.get("evidence_type"),
            )
            if key in seen:
                continue
            seen.add(key)
            merged.append(dict(claim))
    return merged


def _extract_place_detail_base(html: str, public_place_id: str | None) -> dict[str, object] | None:
    if type(public_place_id) is not str or not public_place_id.isdigit():
        return None
    marker = json.dumps(f"PlaceDetailBase:{public_place_id}", ensure_ascii=False)
    marker_index = html.find(marker)
    if marker_index < 0:
        return None
    colon_index = html.find(":", marker_index + len(marker))
    object_index = html.find("{", colon_index)
    if colon_index < 0 or object_index < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(html[object_index:])
    except (json.JSONDecodeError, RecursionError):
        return None
    if type(value) is not dict:
        return None
    response_id = value.get("id")
    if response_id is not None and str(response_id) != public_place_id:
        return None
    return value


def _nonnegative_int_from_dict(item: dict[str, object] | None, key: str) -> int | None:
    if item is None:
        return None
    value = item.get(key)
    if type(value) is int and value >= 0:
        return value
    return None


def _string_list_from_dict(item: dict[str, object], key: str) -> tuple[str, ...]:
    value = item.get(key)
    if type(value) is not list:
        return ()
    return tuple(_clean_text(child) for child in value if type(child) is str and _clean_text(child))


def extract_store_identity(html: str, final_url: str, observed_at_utc: str) -> StoreIdentityPreview:
    final_url = canonical_public_place_url(final_url)
    if type(html) is not str or len(html) > _MAX_HTML_CHARS:
        raise ValueError("HTML exceeds the character limit")
    try:
        datetime.strptime(observed_at_utc, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError) as exc:
        raise ValueError("observed_at_utc must be UTC YYYY-MM-DDTHH:MM:SSZ") from exc

    parser = _MetadataParser()
    parser.feed(html)
    objects = _parse_json_ld(parser.json_ld)
    og_name = _strip_naver_suffix(parser.meta.get("og:title", ""))
    business = _select_business_entity(objects, og_name)
    business_objects = (business,) if business is not None else ()
    public_place_id = extract_public_place_id(final_url)
    place_detail = _extract_place_detail_base(html, public_place_id)
    place_detail_objects = (place_detail,) if place_detail is not None else ()

    name = _first_text(business_objects, "name") or _first_text(place_detail_objects, "name") or og_name
    category = _first_text(business_objects, "servesCuisine") or _first_text(place_detail_objects, "category") or parser.meta.get("place:category", "")
    description = (
        _first_text(business_objects, "description")
        or _first_text(place_detail_objects, "description")
        or _first_text(place_detail_objects, "road")
        or parser.meta.get("og:description", "")
    )
    address = _first_address(business_objects) or _first_text(place_detail_objects, "roadAddress") or _first_text(place_detail_objects, "address")
    offerings = _collect_offerings(business_objects)
    amenities = _string_list_from_dict(place_detail, "conveniences") if place_detail is not None else ()
    visitor_review_count = _nonnegative_int_from_dict(place_detail, "visitorReviewsTotal")
    blog_review_count = _nonnegative_int_from_dict(place_detail, "cafeBlogReviewsTotal")

    name = _bounded_preview_field(name, 100)
    category = _bounded_preview_field(category, 100)
    description = _bounded_preview_field(description, 500)
    address = _bounded_preview_field(address, 300)
    offerings = _dedupe(tuple(_bounded_preview_field(item, 100) for item in offerings))[:_MAX_OFFERINGS]
    amenities = _dedupe(tuple(_bounded_preview_field(item, 100) for item in amenities))[:_MAX_OFFERINGS]

    values = {
        "NAME": name,
        "CATEGORY": category,
        "DESCRIPTION": description,
        "ADDRESS": address,
    }
    claims = [
        SourceClaim(field, _bounded_claim(text), final_url)
        for field, text in values.items()
        if text
    ]
    claims.extend(SourceClaim("OFFERING", _bounded_claim(item), final_url) for item in offerings)

    keyword_candidates = (
        item for item in (category, *offerings) if len(item) <= _MAX_IDENTITY_KEYWORD_CHARS
    )
    keywords = _dedupe(tuple(keyword_candidates))[:5]
    status = "NEEDS_CONFIRMATION" if name and category else "INSUFFICIENT_PUBLIC_DATA"
    return StoreIdentityPreview(
        public_place_id=public_place_id,
        canonical_url=final_url,
        observed_at_utc=observed_at_utc,
        display_name=name,
        category=category,
        description=description,
        address=address,
        visitor_review_count=visitor_review_count,
        blog_review_count=blog_review_count,
        offerings=offerings,
        source_claims=tuple(claims),
        identity_keywords=keywords,
        amenities=amenities,
        tone="담백하고 친근하게",
        status=status,
    )


def extract_store_identity_from_visible_text(
    visible_text: str,
    source_url: str,
    observed_at_utc: str,
) -> StoreIdentityPreview:
    canonical_url = canonical_public_place_url(source_url)
    if type(visible_text) is not str or len(visible_text) > _MAX_VISIBLE_TEXT_CHARS:
        raise ValueError("visible text exceeds the character limit")
    try:
        datetime.strptime(observed_at_utc, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError) as exc:
        raise ValueError("observed_at_utc must be UTC YYYY-MM-DDTHH:MM:SSZ") from exc
    public_place_id = extract_public_place_id(canonical_url)
    if public_place_id is None:
        raise ValueError("visible text import requires a public Place ID")

    lines = _visible_text_lines(visible_text)
    description = _bounded_preview_field(_visible_text_after_label(lines, "description"), 500)
    address = _bounded_preview_field(_visible_text_after_label(lines, "address"), 300)
    offerings = _dedupe(
        tuple(_bounded_preview_field(item, 100) for item in _visible_text_list_after_label(lines, "offerings"))
    )[:_MAX_OFFERINGS]

    header_lines = [line for line in lines if not _is_visible_text_control_line(line)]
    name = _bounded_preview_field(header_lines[0] if header_lines else "", 100)
    category = ""
    for line in header_lines[1:6]:
        if line == description or line == address or line in offerings:
            continue
        category = _bounded_preview_field(line, 100)
        break
    keyword_candidates = (item for item in (category, *offerings) if len(item) <= _MAX_IDENTITY_KEYWORD_CHARS)
    return StoreIdentityPreview(
        public_place_id=public_place_id,
        canonical_url=canonical_url,
        observed_at_utc=observed_at_utc,
        display_name=name,
        category=category,
        description=description,
        address=address,
        visitor_review_count=None,
        blog_review_count=None,
        offerings=offerings,
        source_claims=(),
        identity_keywords=_dedupe(tuple(keyword_candidates))[:5],
        amenities=(),
        tone="담백하고 친근하게",
        status="OWNER_CONFIRMATION_REQUIRED",
    )


def _parse_json_ld(raw_documents: list[str]) -> tuple[dict[str, object], ...]:
    if (
        len(raw_documents) > _MAX_JSON_LD_DOCUMENTS
        or sum(len(raw) for raw in raw_documents) > _MAX_JSON_LD_CHARS
    ):
        raise PublicPageUnavailable("public page JSON-LD is too complex")
    found: list[dict[str, object]] = []
    for raw in raw_documents:
        try:
            value = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        except RecursionError as exc:
            raise PublicPageUnavailable("public page JSON-LD is too complex") from exc
        queue = deque(value if isinstance(value, list) else [value])
        while queue:
            item = queue.popleft()
            if not isinstance(item, dict):
                continue
            if len(found) >= _MAX_JSON_LD_NODES:
                raise PublicPageUnavailable("public page JSON-LD is too complex")
            graph = item.get("@graph")
            if isinstance(graph, list):
                queue.extend(graph)
            found.append(item)
    return tuple(found)


def _first_text(objects: tuple[dict[str, object], ...], key: str) -> str:
    for item in objects:
        value = item.get(key)
        if isinstance(value, str) and _clean_text(value):
            return _clean_text(value)
        if isinstance(value, list):
            if len(value) > _MAX_JSON_LD_NODES:
                raise PublicPageUnavailable("public page JSON-LD is too complex")
            for child in value:
                if isinstance(child, str) and _clean_text(child):
                    return _clean_text(child)
    return ""


def _select_business_entity(
    objects: tuple[dict[str, object], ...],
    expected_name: str,
) -> dict[str, object] | None:
    businesses = tuple(item for item in objects if _is_local_business(item))
    if expected_name:
        normalized_name = _clean_text(expected_name).casefold()
        matching = tuple(
            item
            for item in businesses
            if isinstance(item.get("name"), str)
            and _clean_text(item["name"]).casefold() == normalized_name
        )
        if len(matching) == 1:
            return matching[0]
        return None
    if len(businesses) == 1:
        return businesses[0]
    return None


def _is_local_business(item: dict[str, object]) -> bool:
    raw_type = item.get("@type")
    types = raw_type if isinstance(raw_type, list) else [raw_type]
    return any(isinstance(value, str) and value in _LOCAL_BUSINESS_TYPES for value in types)


def _first_address(objects: tuple[dict[str, object], ...]) -> str:
    for item in objects:
        value = item.get("address")
        if isinstance(value, str):
            return _clean_text(value)
        if isinstance(value, dict):
            pieces = [
                _clean_text(value.get(key, ""))
                for key in ("streetAddress", "addressLocality", "addressRegion")
                if isinstance(value.get(key), str)
            ]
            if pieces:
                return " ".join(_dedupe(tuple(pieces)))
    return ""


def _collect_offerings(objects: tuple[dict[str, object], ...]) -> tuple[str, ...]:
    names: list[str] = []
    for item in objects:
        offers = item.get("makesOffer")
        queue = offers if isinstance(offers, list) else [offers]
        if len(queue) > _MAX_JSON_LD_NODES:
            raise PublicPageUnavailable("public page JSON-LD is too complex")
        for offer in queue:
            if not isinstance(offer, dict):
                continue
            offered = offer.get("itemOffered")
            if isinstance(offered, dict) and isinstance(offered.get("name"), str):
                names.append(_clean_text(offered["name"]))
        menu = item.get("hasMenu")
        _collect_menu_names(menu, names)
    return _dedupe(tuple(name for name in names if name))[:_MAX_OFFERINGS]


def _collect_menu_names(value: object, names: list[str]) -> None:
    stack: list[tuple[object, int]] = [(value, 0)]
    visited = 0
    while stack:
        item, depth = stack.pop()
        if item is None:
            continue
        visited += 1
        if visited > _MAX_JSON_LD_NODES or depth > _MAX_MENU_DEPTH:
            raise PublicPageUnavailable("public page JSON-LD is too complex")
        if isinstance(item, list):
            if len(item) > _MAX_JSON_LD_NODES:
                raise PublicPageUnavailable("public page JSON-LD is too complex")
            stack.extend((child, depth + 1) for child in reversed(item))
            continue
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("name"), str) and item.get("@type") == "MenuItem":
            names.append(_clean_text(item["name"]))
        for key in ("hasMenuItem", "hasMenuSection"):
            child = item.get(key)
            if child is not None:
                stack.append((child, depth + 1))


def _visible_text_lines(visible_text: str) -> tuple[str, ...]:
    lines: list[str] = []
    for raw_line in visible_text.splitlines():
        line = _clean_text(raw_line)
        if not line:
            continue
        if _is_visible_text_review_line(line):
            break
        lines.append(line)
    return tuple(lines)


def _visible_text_after_label(lines: tuple[str, ...], key: str) -> str:
    values = _visible_text_list_after_label(lines, key, max_items=1)
    return values[0] if values else ""


def _visible_text_list_after_label(
    lines: tuple[str, ...],
    key: str,
    *,
    max_items: int = _MAX_OFFERINGS,
) -> tuple[str, ...]:
    labels = _VISIBLE_TEXT_LABELS[key]
    for index, line in enumerate(lines):
        if _normalized_visible_label(line) not in labels:
            continue
        values: list[str] = []
        for candidate in lines[index + 1:]:
            if _is_visible_text_control_line(candidate):
                break
            if _looks_like_price_only(candidate):
                continue
            values.append(candidate)
            if len(values) >= max_items:
                break
        return _dedupe(tuple(values))
    return ()


def _is_visible_text_control_line(line: str) -> bool:
    normalized = _normalized_visible_label(line)
    if normalized in _VISIBLE_TEXT_STOP_LABELS:
        return True
    return any(normalized in labels for labels in _VISIBLE_TEXT_LABELS.values())


def _is_visible_text_review_line(line: str) -> bool:
    normalized = _normalized_visible_label(line)
    return normalized in {"리뷰", "방문자리뷰", "블로그리뷰"} or "방문자 리뷰" in line or "블로그 리뷰" in line


def _normalized_visible_label(line: str) -> str:
    return _clean_text(line).rstrip(":：").casefold()


def _looks_like_price_only(line: str) -> bool:
    compact = line.replace(",", "").replace("원", "").strip()
    return bool(compact) and compact.isdigit()


def _strip_naver_suffix(value: str) -> str:
    return re.sub(r"\s*(?::|-|\|)\s*네이버\s*$", "", _clean_text(value), flags=re.IGNORECASE)


def _clean_text(value: str) -> str:
    return " ".join(value.split())


def _bounded_claim(value: str) -> str:
    cleaned = _clean_text(value)
    return cleaned[:_MAX_CLAIM_CHARS]


def _bounded_preview_field(value: str, max_chars: int) -> str:
    return _clean_text(value)[:max_chars].rstrip()


def _dedupe(values: tuple[str, ...]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = _clean_text(value)
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            result.append(cleaned)
    return tuple(result)
