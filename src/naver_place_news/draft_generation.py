from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
import unicodedata

from .model import NewsDraft
from .repository import Repository

_REQUEST_KEYS = frozenset(("store_id", "source_materials", "facts", "forbidden_terms", "publish_at"))
_SOURCE_KEYS = frozenset(("source_id", "text"))
_FACT_KEYS = frozenset(("fact_id", "text", "source_ids"))
_MAX_MATERIALS = 20
_MAX_FACTS = 50
_MAX_FORBIDDEN_TERMS = 50
_MAX_ID_CHARS = 128
_MAX_SOURCE_TEXT_CHARS = 20_000
_MAX_FACT_TEXT_CHARS = 500
_MAX_FORBIDDEN_TERM_CHARS = 100


class EvidenceValidationError(ValueError):
    pass


class GeneratedCandidateError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class SourceMaterial:
    source_id: str
    text: str

    def to_dict(self) -> dict[str, str]:
        return {"source_id": self.source_id, "text": self.text}


@dataclass(frozen=True, slots=True)
class FactEvidence:
    fact_id: str
    text: str
    source_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {"fact_id": self.fact_id, "text": self.text, "source_ids": list(self.source_ids)}


@dataclass(frozen=True, slots=True)
class Candidate:
    candidate_id: str
    title: str
    body: str

    def to_dict(self) -> dict[str, str]:
        return {"candidate_id": self.candidate_id, "title": self.title, "body": self.body}


@dataclass(frozen=True, slots=True)
class DraftGenerationRequest:
    store_id: str
    source_materials: tuple[SourceMaterial, ...]
    facts: tuple[FactEvidence, ...]
    forbidden_terms: tuple[str, ...]
    publish_at: str | None

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "DraftGenerationRequest":
        if type(value) is not dict or set(value) != _REQUEST_KEYS:
            raise ValueError(f"generation request must have exact keys: {tuple(sorted(_REQUEST_KEYS))}")
        store_id = _bounded_string("store_id", value["store_id"], _MAX_ID_CHARS)
        materials = _parse_materials(value["source_materials"])
        facts = _parse_facts(value["facts"], materials)
        forbidden_terms = _parse_string_list(
            "forbidden_terms",
            value["forbidden_terms"],
            allow_empty=True,
            max_items=_MAX_FORBIDDEN_TERMS,
            max_chars=_MAX_FORBIDDEN_TERM_CHARS,
        )
        publish_at = value["publish_at"]
        if publish_at is not None:
            publish_at = _nonblank_string("publish_at", publish_at)
            try:
                datetime.strptime(publish_at, "%Y-%m-%dT%H:%M:%SZ")
            except ValueError as exc:
                raise ValueError("publish_at must be UTC YYYY-MM-DDTHH:MM:SSZ or null") from exc
        return cls(store_id, materials, facts, forbidden_terms, publish_at)

    def to_dict(self) -> dict[str, object]:
        return {
            "store_id": self.store_id,
            "source_materials": [material.to_dict() for material in self.source_materials],
            "facts": [fact.to_dict() for fact in self.facts],
            "forbidden_terms": list(self.forbidden_terms),
            "publish_at": self.publish_at,
        }

    def to_persistence_dict(self) -> dict[str, object]:
        return {
            "store_id": self.store_id,
            "source_materials": [{"source_id": material.source_id} for material in self.source_materials],
            "facts": [fact.to_dict() for fact in self.facts],
            "forbidden_terms": list(self.forbidden_terms),
            "publish_at": self.publish_at,
        }


class CandidateGenerator(Protocol):
    def generate(self, request: DraftGenerationRequest) -> tuple[Candidate, ...]: ...


class TemplateCandidateGenerator:
    _TITLES = ("새소식 안내드립니다", "새로운 소식을 전합니다", "꼭 확인해 주세요")
    _PREFIXES = ("안내드립니다.", "새로운 소식을 전해드립니다.", "확인해 주세요.")

    def generate(self, request: DraftGenerationRequest) -> tuple[Candidate, ...]:
        facts = " ".join(fact.text for fact in request.facts)
        return tuple(
            Candidate(f"candidate-{index}", title, f"{prefix} {facts}")
            for index, (title, prefix) in enumerate(zip(self._TITLES, self._PREFIXES), start=1)
        )


class DraftGenerationService:
    def __init__(self, repository: Repository, generator: CandidateGenerator):
        self.repository = repository
        self.generator = generator

    def generate(self, request: DraftGenerationRequest) -> dict[str, object]:
        candidates = tuple(self.generator.generate(request))
        self._validate_candidates(request, candidates)
        payloads = [candidate.to_dict() for candidate in candidates]
        generation_id = self.repository.create_generation(request.to_persistence_dict(), payloads)
        return {"generation_id": generation_id, "state": "GENERATED", "candidates": payloads}

    def select(self, generation_id: str, candidate_id: str) -> dict[str, object]:
        if type(generation_id) is not str or not generation_id.strip():
            raise ValueError("generation_id must not be blank")
        if type(candidate_id) is not str or not candidate_id.strip():
            raise ValueError("candidate_id must not be blank")
        draft_id = self.repository.select_generation_candidate(generation_id, candidate_id)
        return {"generation_id": generation_id, "candidate_id": candidate_id, "draft_id": draft_id, "state": "DRAFT"}

    @staticmethod
    def _validate_candidates(request: DraftGenerationRequest, candidates: tuple[Candidate, ...]) -> None:
        if len(candidates) != 3:
            raise GeneratedCandidateError("generator must return exactly three candidates")
        if any(
            type(candidate) is not Candidate
            or type(candidate.candidate_id) is not str
            or type(candidate.title) is not str
            or type(candidate.body) is not str
            for candidate in candidates
        ):
            raise GeneratedCandidateError("generator returned an invalid candidate type")
        identifiers = [candidate.candidate_id for candidate in candidates]
        if len(set(identifiers)) != 3 or any(not identifier.strip() for identifier in identifiers):
            raise GeneratedCandidateError("candidate IDs must be unique and nonblank")
        fact_text = " ".join(fact.text for fact in request.facts)
        allowed_bodies = {_normalize(f"{prefix} {fact_text}") for prefix in TemplateCandidateGenerator._PREFIXES}
        for candidate in candidates:
            try:
                NewsDraft.from_dict(
                    {
                        "store_id": request.store_id,
                        "title": candidate.title,
                        "body": candidate.body,
                        "image_paths": [],
                        "publish_at": request.publish_at,
                    }
                )
            except (TypeError, ValueError) as exc:
                raise GeneratedCandidateError("candidate violates draft constraints") from exc
            combined = _normalize(f"{candidate.title} {candidate.body}")
            if any(_normalize(term) in combined for term in request.forbidden_terms):
                raise GeneratedCandidateError("candidate contains a forbidden term")
            if any(_normalize(fact.text) not in _normalize(candidate.body) for fact in request.facts):
                raise GeneratedCandidateError("candidate is not grounded in every fact")
            if candidate.title not in TemplateCandidateGenerator._TITLES or _normalize(candidate.body) not in allowed_bodies:
                raise GeneratedCandidateError("candidate contains unsupported content")


def _parse_materials(value: object) -> tuple[SourceMaterial, ...]:
    if type(value) is not list or not value:
        raise EvidenceValidationError("source_materials must be a nonempty array")
    if len(value) > _MAX_MATERIALS:
        raise EvidenceValidationError("source_materials exceeds the item limit")
    materials: list[SourceMaterial] = []
    for raw in value:
        if type(raw) is not dict or set(raw) != _SOURCE_KEYS:
            raise EvidenceValidationError("source material has invalid keys")
        materials.append(
            SourceMaterial(
                _bounded_string("source_id", raw["source_id"], _MAX_ID_CHARS),
                _bounded_string("text", raw["text"], _MAX_SOURCE_TEXT_CHARS),
            )
        )
    if len({material.source_id for material in materials}) != len(materials):
        raise EvidenceValidationError("source IDs must be unique")
    return tuple(materials)


def _parse_facts(value: object, materials: tuple[SourceMaterial, ...]) -> tuple[FactEvidence, ...]:
    if type(value) is not list or not value:
        raise EvidenceValidationError("facts must be a nonempty array")
    if len(value) > _MAX_FACTS:
        raise EvidenceValidationError("facts exceeds the item limit")
    by_id = {material.source_id: material for material in materials}
    facts: list[FactEvidence] = []
    for raw in value:
        if type(raw) is not dict or set(raw) != _FACT_KEYS:
            raise EvidenceValidationError("fact has invalid keys")
        fact_id = _bounded_string("fact_id", raw["fact_id"], _MAX_ID_CHARS)
        text = _bounded_string("text", raw["text"], _MAX_FACT_TEXT_CHARS)
        source_ids = _parse_string_list(
            "source_ids", raw["source_ids"], allow_empty=False, max_items=_MAX_MATERIALS, max_chars=_MAX_ID_CHARS
        )
        if any(source_id not in by_id for source_id in source_ids):
            raise EvidenceValidationError("fact references an unknown source")
        if not any(_normalize(text) in _normalize(by_id[source_id].text) for source_id in source_ids):
            raise EvidenceValidationError("fact is not supported by referenced material")
        facts.append(FactEvidence(fact_id, text, source_ids))
    if len({fact.fact_id for fact in facts}) != len(facts):
        raise EvidenceValidationError("fact IDs must be unique")
    return tuple(facts)


def _parse_string_list(
    name: str,
    value: object,
    *,
    allow_empty: bool,
    max_items: int,
    max_chars: int,
) -> tuple[str, ...]:
    if type(value) is not list or (not allow_empty and not value):
        raise EvidenceValidationError(f"{name} must be {'an' if allow_empty else 'a nonempty'} array")
    if len(value) > max_items:
        raise EvidenceValidationError(f"{name} exceeds the item limit")
    parsed = tuple(_bounded_string(name, item, max_chars) for item in value)
    if len(set(parsed)) != len(parsed):
        raise EvidenceValidationError(f"{name} must not contain duplicates")
    return parsed


def _nonblank_string(name: str, value: object) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be a nonblank string")
    return value


def _bounded_string(name: str, value: object, max_chars: int) -> str:
    parsed = _nonblank_string(name, value)
    if len(parsed) > max_chars:
        raise EvidenceValidationError(f"{name} exceeds the character limit")
    return parsed


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())
