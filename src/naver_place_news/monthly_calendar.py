from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime

from .store_research import (
    canonical_public_place_url,
    claim_id_for,
    extract_public_place_id,
    validate_public_place_url,
)


_REQUEST_KEYS = frozenset(("identity", "start_month", "forbidden_terms"))
_IDENTITY_KEYS = frozenset(
    (
        "research_id",
        "owner_facts_revision",
        "public_place_id",
        "canonical_url",
        "observed_at_utc",
        "display_name",
        "category",
        "description",
        "address",
        "offerings",
        "source_claims",
        "identity_keywords",
        "tone",
        "status",
        "confirmed",
    )
)
_CLAIM_KEYS = frozenset(("claim_id", "field", "text", "source_url", "evidence_type"))
_ALLOWED_FIELDS = frozenset(("NAME", "CATEGORY", "DESCRIPTION", "ADDRESS", "OFFERING"))
_STYLES = ("FRIENDLY", "INFORMATIONAL", "CALL_TO_ACTION")
_MONTH_PREVIEW_COUNT = 12
_DEFAULT_BLOCKED = (
    "최고",
    "무조건",
    "전문가가 인정한",
    "놀라운",
    "특별한 경험",
    "많은 분들이",
    "많은 사랑 부탁드립니다",
    "경험해 보세요",
    "선사합니다",
    "꼭 방문",
    "풍부한",
)


class IdentityNotConfirmedError(ValueError):
    pass


class UngroundedCandidateError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ConfirmedClaim:
    claim_id: str
    field: str
    text: str
    source_url: str
    evidence_type: str

    @property
    def reference(self) -> str:
        return self.claim_id


@dataclass(frozen=True, slots=True)
class ConfirmedStoreIdentity:
    research_id: str
    owner_facts_revision: int | None
    public_place_id: str | None
    canonical_url: str
    observed_at_utc: str
    display_name: str
    category: str
    description: str
    address: str
    offerings: tuple[str, ...]
    source_claims: tuple[ConfirmedClaim, ...]
    identity_keywords: tuple[str, ...]
    tone: str

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "ConfirmedStoreIdentity":
        if type(value) is not dict:
            raise ValueError("identity has invalid keys")
        if value.get("confirmed") is not True:
            raise IdentityNotConfirmedError("identity must be confirmed")
        if set(value) != _IDENTITY_KEYS:
            raise ValueError("identity has invalid keys")
        research_id = _bounded_string("research_id", value["research_id"], 64)
        if re.fullmatch(r"[0-9a-f]{64}", research_id) is None:
            raise ValueError("research_id must be a lowercase SHA-256 value")
        owner_facts_revision = value["owner_facts_revision"]
        if owner_facts_revision is not None and (
            type(owner_facts_revision) is not int or owner_facts_revision < 1
        ):
            raise ValueError("owner_facts_revision must be a positive integer or null")
        public_place_id = value["public_place_id"]
        if public_place_id is not None and (type(public_place_id) is not str or not public_place_id.isdigit()):
            raise ValueError("public_place_id must be numeric or null")
        canonical_url = _bounded_string("canonical_url", value["canonical_url"], 2048)
        validate_public_place_url(canonical_url)
        if canonical_url != canonical_public_place_url(canonical_url):
            raise ValueError("canonical_url must not contain query or fragment")
        observed = _bounded_string("observed_at_utc", value["observed_at_utc"], 32)
        try:
            datetime.strptime(observed, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError as exc:
            raise ValueError("observed_at_utc must be UTC") from exc
        display_name = _bounded_string("display_name", value["display_name"], 100)
        category = _bounded_string("category", value["category"], 100)
        description = _optional_string("description", value["description"], 500)
        address = _optional_string("address", value["address"], 300)
        offerings = _string_list("offerings", value["offerings"], 20, 100, allow_empty=True)
        keywords = _string_list("identity_keywords", value["identity_keywords"], 5, 50, allow_empty=True)
        tone = _bounded_string("tone", value["tone"], 100)
        status = _bounded_string("status", value["status"], 40)
        if status not in {"NEEDS_CONFIRMATION", "CONFIRMED", "OWNER_CONFIRMED"}:
            raise ValueError("identity status cannot be confirmed")
        evidence_type = "OWNER_FACTS" if status == "OWNER_CONFIRMED" else "PUBLIC_PAGE"
        claims = _parse_claims(value["source_claims"], canonical_url, public_place_id, evidence_type)
        _require_claim(claims, "NAME", display_name)
        _require_claim(claims, "CATEGORY", category)
        if description:
            _require_claim(claims, "DESCRIPTION", description)
        if address:
            _require_claim(claims, "ADDRESS", address)
        for offering in offerings:
            if any(claim.field == "OFFERING" and claim.text == offering for claim in claims):
                continue
            # Suggested offerings may be removed during confirmation, but new unsupported ones cannot be added.
            raise ValueError("offering is not grounded in source claims")
        return cls(
            research_id,
            owner_facts_revision,
            public_place_id,
            canonical_url,
            observed,
            display_name,
            category,
            description,
            address,
            offerings,
            claims,
            keywords,
            tone,
        )


@dataclass(frozen=True, slots=True)
class MonthlyCalendarRequest:
    identity: ConfirmedStoreIdentity
    start_month: str
    forbidden_terms: tuple[str, ...]

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "MonthlyCalendarRequest":
        if type(value) is not dict or set(value) != _REQUEST_KEYS:
            raise ValueError("monthly calendar request has invalid keys")
        identity = ConfirmedStoreIdentity.from_dict(value["identity"])  # type: ignore[arg-type]
        start_month = _bounded_string("start_month", value["start_month"], 7)
        month_match = re.fullmatch(r"([0-9]{4})-(0[1-9]|1[0-2])", start_month)
        if month_match is None:
            raise ValueError("start_month must be YYYY-MM")
        start_year = int(month_match.group(1))
        start_month_number = int(month_match.group(2))
        end_year, _ = _add_months(start_year, start_month_number, _MONTH_PREVIEW_COUNT - 1)
        if start_year < 1 or end_year > 9999:
            raise ValueError("start_month exceeds the supported twelve-month range")
        forbidden = _string_list("forbidden_terms", value["forbidden_terms"], 50, 100, allow_empty=True)
        return cls(identity, start_month, forbidden)


class MonthlyPreviewGenerator:
    def generate(self, request: MonthlyCalendarRequest) -> dict[str, object]:
        year, month = map(int, request.start_month.split("-"))
        months: list[dict[str, object]] = []
        for offset in range(_MONTH_PREVIEW_COUNT):
            current_year, current_month = _add_months(year, month, offset)
            year_month = f"{current_year:04d}-{current_month:02d}"
            theme, selected_claims = self._theme(request.identity, offset)
            candidates = [
                self._candidate(request.identity, year_month, theme, selected_claims, style)
                for style in _STYLES
            ]
            claim_text_by_id = {
                claim.claim_id: claim.text for claim in request.identity.source_claims
            }
            self._validate_candidates(candidates, request.forbidden_terms, claim_text_by_id)
            months.append({"year_month": year_month, "theme": theme, "candidates": candidates})
        return {
            "scope": "PREVIEW_ONLY",
            "source_url": request.identity.canonical_url,
            "observed_at_utc": request.identity.observed_at_utc,
            "months": months,
        }

    @staticmethod
    def _theme(identity: ConfirmedStoreIdentity, offset: int) -> tuple[str, tuple[ConfirmedClaim, ...]]:
        base = (
            _claim(identity.source_claims, "NAME", identity.display_name),
            _claim(identity.source_claims, "CATEGORY", identity.category),
        )
        pattern = offset % 6
        if pattern in {0, 5} and identity.description:
            label = "매장 이야기" if pattern == 0 else "이달의 매장 소개"
            return label, base + (_claim(identity.source_claims, "DESCRIPTION", identity.description),)
        if pattern in {1, 4} and identity.offerings:
            offering = _preferred_offering(identity) if pattern == 1 else identity.offerings[min(1, len(identity.offerings) - 1)]
            label = "대표 상품·서비스" if pattern == 1 else "또 다른 상품·서비스"
            return label, base + (_claim(identity.source_claims, "OFFERING", offering),)
        if pattern == 2 and identity.address:
            return "찾아오는 길", base + (_claim(identity.source_claims, "ADDRESS", identity.address),)
        if pattern == 3 and identity.description:
            return "매장 특징", base + (_claim(identity.source_claims, "DESCRIPTION", identity.description),)
        if pattern == 4 and identity.description:
            return "방문 전 참고", base + (_claim(identity.source_claims, "DESCRIPTION", identity.description),)
        if pattern == 5 and identity.address:
            return "방문 전 위치 확인", base + (_claim(identity.source_claims, "ADDRESS", identity.address),)
        fallback_labels = (
            "매장 한눈에 보기",
            "업종과 특징",
            "방문 전 참고",
            "매장 기본 안내",
            "이달의 참고사항",
            "처음 방문 안내",
        )
        return fallback_labels[pattern], base

    @staticmethod
    def _candidate(
        identity: ConfirmedStoreIdentity,
        year_month: str,
        theme: str,
        claims: tuple[ConfirmedClaim, ...],
        style: str,
    ) -> dict[str, object]:
        month_label = f"{int(year_month[-2:])}월"
        focus = claims[-1]
        if focus.evidence_type == "OWNER_FACTS" and focus.field == "DESCRIPTION":
            focus_sentence = f"사용자가 확인한 매장 소개는 “{focus.text}”입니다."
        elif focus.evidence_type == "OWNER_FACTS" and focus.field == "OFFERING":
            focus_sentence = f"사용자가 확인한 상품·서비스는 “{focus.text}”입니다."
        elif focus.evidence_type == "OWNER_FACTS" and focus.field == "ADDRESS":
            focus_sentence = f"사용자가 확인한 매장 주소는 {focus.text}입니다."
        elif focus.evidence_type == "OWNER_FACTS":
            focus_sentence = f"사용자가 확인한 업종은 {identity.category}입니다."
        elif focus.field == "DESCRIPTION":
            focus_sentence = f"매장 소개에는 “{focus.text}”라고 적혀 있습니다."
        elif focus.field == "OFFERING":
            focus_sentence = f"매장 안내에서 {_as_object(focus.text)} 확인할 수 있습니다."
        elif focus.field == "ADDRESS":
            focus_sentence = f"매장 주소는 {focus.text}입니다."
        else:
            focus_sentence = f"업종은 {identity.category}입니다."

        voice = _tone_profile(identity.tone)
        theme_object = _as_object(theme)
        if style == "FRIENDLY":
            title = f"{month_label} {identity.display_name}, {theme}"
            if voice == "FORMAL":
                body = f"{identity.display_name}의 {month_label} 소식을 전해드립니다. {identity.category} 매장으로, 이번에는 {theme_object} 안내드립니다. {focus_sentence}"
            else:
                body = f"{identity.display_name}의 {month_label} 이야기를 전해요. {identity.category} 매장이에요. 이번에는 {theme_object} 함께 볼게요. {focus_sentence}"
        elif style == "INFORMATIONAL":
            title = f"{month_label} {identity.display_name} 안내"
            if voice == "WARM":
                body = f"{identity.display_name}은 {identity.category} 매장입니다. {month_label}에는 {theme_object} 차분히 전할게요. {focus_sentence}"
            else:
                body = f"{identity.display_name}은 {identity.category} 매장입니다. {month_label} 안내 주제는 {theme}입니다. {focus_sentence}"
        else:
            title = f"{month_label} {identity.display_name} 참고하기"
            if voice == "FORMAL":
                body = f"{identity.category} 매장을 찾고 계시다면 {month_label} {identity.display_name}의 {theme_object} 참고해 주세요. {focus_sentence}"
            else:
                body = f"{identity.category} 매장을 찾고 있다면 {month_label}에는 {identity.display_name}의 {theme_object} 살펴보세요. {focus_sentence}"

        return {
            "candidate_id": f"{year_month}-{style.casefold().replace('_', '-')}",
            "style": style,
            "title": _fit_title(title),
            "body": body,
            "facts_used": [claim.reference for claim in claims],
            "operator_checks": [
                (
                    "사용자가 확인한 Owner Facts가 현재도 유효한지 확인"
                    if focus.evidence_type == "OWNER_FACTS"
                    else "공개 정보가 현재도 유효한지 확인"
                ),
                "행사·할인·날짜 문구가 새로 추가되지 않았는지 확인",
            ],
            "theme": theme,
        }

    @staticmethod
    def _validate_candidates(
        candidates: list[dict[str, object]],
        forbidden_terms: tuple[str, ...],
        claim_text_by_id: dict[str, str] | None = None,
    ) -> None:
        if len(candidates) != 3 or {candidate["style"] for candidate in candidates} != set(_STYLES):
            raise ValueError("generator must return the three required styles")
        blocked = tuple(_DEFAULT_BLOCKED) + forbidden_terms
        for candidate in candidates:
            title = candidate["title"]
            body = candidate["body"]
            if type(title) is not str or not 5 <= len(title) <= 40:
                raise ValueError("candidate title violates length constraints")
            if type(body) is not str or not 10 <= len(body) <= 1000:
                raise ValueError("candidate body violates length constraints")
            combined = _normalize(f"{title} {body}")
            if any(_normalize(term) in combined for term in blocked):
                raise ValueError("candidate contains a forbidden term")
            if claim_text_by_id is not None:
                facts_used = candidate.get("facts_used")
                if type(facts_used) is not list or not facts_used:
                    raise UngroundedCandidateError("candidate is not grounded in source claims")
                for claim_id in facts_used:
                    if type(claim_id) is not str or claim_id not in claim_text_by_id:
                        raise UngroundedCandidateError("candidate is not grounded in source claims")
                    if _normalize(claim_text_by_id[claim_id]) not in combined:
                        raise UngroundedCandidateError("candidate declares an unused source claim")


def _parse_claims(
    value: object,
    canonical_url: str,
    public_place_id: str | None,
    expected_evidence_type: str,
) -> tuple[ConfirmedClaim, ...]:
    if type(value) is not list or not value or len(value) > 50:
        raise ValueError("source_claims must be a nonempty bounded array")
    claims: list[ConfirmedClaim] = []
    for raw in value:
        if type(raw) is not dict or set(raw) != _CLAIM_KEYS:
            raise ValueError("source claim has invalid keys")
        field = _bounded_string("field", raw["field"], 20)
        if field not in _ALLOWED_FIELDS:
            raise ValueError("source claim field is invalid")
        text = _bounded_string("text", raw["text"], 500)
        source_url = _bounded_string("source_url", raw["source_url"], 2048)
        evidence_type = _bounded_string("evidence_type", raw["evidence_type"], 20)
        if evidence_type != expected_evidence_type:
            raise ValueError("source claim evidence_type does not match identity status")
        validate_public_place_url(source_url)
        if source_url != canonical_public_place_url(source_url):
            raise ValueError("source claims must not contain query or fragment")
        source_place_id = extract_public_place_id(source_url)
        if public_place_id is not None:
            if source_place_id != public_place_id:
                raise ValueError("source claims must belong to the same store ID")
        elif source_url != canonical_url:
            raise ValueError("source claims must belong to the same store URL")
        claim_id = _bounded_string("claim_id", raw["claim_id"], 64)
        if claim_id != claim_id_for(field, text, source_url, evidence_type):
            raise ValueError("source claim_id is invalid")
        claims.append(ConfirmedClaim(claim_id, field, text, source_url, evidence_type))
    if len({claim.reference for claim in claims}) != len(claims):
        raise ValueError("source claims must be unique")
    return tuple(claims)


def _require_claim(claims: tuple[ConfirmedClaim, ...], field: str, text: str) -> None:
    if not any(claim.field == field and claim.text == text for claim in claims):
        raise ValueError(f"{field.casefold()} is not grounded in source claims")


def _claim(claims: tuple[ConfirmedClaim, ...], field: str, text: str) -> ConfirmedClaim:
    for claim in claims:
        if claim.field == field and claim.text == text:
            return claim
    raise ValueError("required claim is missing")


def _preferred_offering(identity: ConfirmedStoreIdentity) -> str:
    normalized_keywords = {_normalize(keyword) for keyword in identity.identity_keywords}
    for offering in identity.offerings:
        if _normalize(offering) in normalized_keywords:
            return offering
    return identity.offerings[0]


def _tone_profile(tone: str) -> str:
    normalized = _normalize(tone)
    if any(term in normalized for term in ("정중", "격식", "공식", "차분")):
        return "FORMAL"
    if any(term in normalized for term in ("친근", "따뜻", "다정", "편안")):
        return "WARM"
    return "PLAIN"


def _add_months(year: int, month: int, offset: int) -> tuple[int, int]:
    index = year * 12 + month - 1 + offset
    return index // 12, index % 12 + 1


def _as_object(value: str) -> str:
    last = value[-1]
    if "가" <= last <= "힣":
        has_final_consonant = (ord(last) - ord("가")) % 28 != 0
        return value + ("을" if has_final_consonant else "를")
    return f"‘{value}’ 항목을"


def _fit_title(value: str) -> str:
    cleaned = " ".join(value.split())[:40].rstrip()
    if len(cleaned) < 5:
        cleaned = f"{cleaned} 새소식"[:40]
    return cleaned


def _bounded_string(name: str, value: object, max_chars: int) -> str:
    if type(value) is not str or not value.strip() or len(value) > max_chars:
        raise ValueError(f"{name} must be a nonblank bounded string")
    return " ".join(value.split())


def _optional_string(name: str, value: object, max_chars: int) -> str:
    if type(value) is not str or len(value) > max_chars:
        raise ValueError(f"{name} must be a bounded string")
    return " ".join(value.split())


def _string_list(name: str, value: object, max_items: int, max_chars: int, *, allow_empty: bool) -> tuple[str, ...]:
    if type(value) is not list or (not allow_empty and not value) or len(value) > max_items:
        raise ValueError(f"{name} must be a bounded array")
    parsed = tuple(_bounded_string(name, item, max_chars) for item in value)
    if len(set(parsed)) != len(parsed):
        raise ValueError(f"{name} must not contain duplicates")
    return parsed


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())
