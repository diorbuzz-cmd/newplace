import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from naver_place_news.draft_generation import (
    Candidate,
    DraftGenerationRequest,
    DraftGenerationService,
    EvidenceValidationError,
    GeneratedCandidateError,
    TemplateCandidateGenerator,
)
from naver_place_news.repository import InvalidTransitionError, Repository


class DraftGenerationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=".")
        self.repository = Repository(Path(self.temp.name) / "state.sqlite3")
        self.repository.initialize()
        self.value = {
            "store_id": "store-1",
            "source_materials": [
                {
                    "source_id": "user-material-1",
                    "text": "여름 신메뉴는 7월 1일부터 판매합니다. 재료 소진 시 조기 종료될 수 있습니다.",
                }
            ],
            "facts": [
                {
                    "fact_id": "fact-1",
                    "text": "여름 신메뉴는 7월 1일부터 판매합니다.",
                    "source_ids": ["user-material-1"],
                },
                {
                    "fact_id": "fact-2",
                    "text": "재료 소진 시 조기 종료될 수 있습니다.",
                    "source_ids": ["user-material-1"],
                },
            ],
            "forbidden_terms": ["무조건", "최고"],
            "publish_at": None,
        }

    def tearDown(self):
        self.temp.cleanup()

    def request(self):
        return DraftGenerationRequest.from_dict(self.value)

    def test_request_rejects_unknown_keys_duplicate_ids_and_unknown_sources(self):
        with self.assertRaises(ValueError):
            DraftGenerationRequest.from_dict(self.value | {"extra": True})
        duplicate = self.value | {"facts": [self.value["facts"][0], self.value["facts"][0]]}
        with self.assertRaises(EvidenceValidationError):
            DraftGenerationRequest.from_dict(duplicate)
        unknown = self.value | {
            "facts": [{"fact_id": "fact-x", "text": "확인되지 않은 사실입니다.", "source_ids": ["missing"]}]
        }
        with self.assertRaises(EvidenceValidationError):
            DraftGenerationRequest.from_dict(unknown)

    def test_request_rejects_fact_not_present_in_referenced_material(self):
        unsupported = self.value | {
            "facts": [{"fact_id": "fact-x", "text": "매일 무료 증정합니다.", "source_ids": ["user-material-1"]}]
        }
        with self.assertRaisesRegex(EvidenceValidationError, "not supported"):
            DraftGenerationRequest.from_dict(unsupported)

    def test_template_generator_returns_three_grounded_valid_candidates(self):
        request = self.request()
        candidates = TemplateCandidateGenerator().generate(request)
        self.assertEqual(len(candidates), 3)
        self.assertEqual(len({candidate.candidate_id for candidate in candidates}), 3)
        for candidate in candidates:
            self.assertTrue(5 <= len(candidate.title) <= 40)
            self.assertTrue(10 <= len(candidate.body) <= 1000)
            for fact in request.facts:
                self.assertIn(fact.text, candidate.body)
            for forbidden in request.forbidden_terms:
                self.assertNotIn(forbidden, candidate.title + candidate.body)

    def test_service_rejects_generator_output_with_forbidden_or_ungrounded_content(self):
        class BadGenerator:
            def generate(self, request):
                return (
                    Candidate("candidate-1", "무조건 확인하세요", "여름 신메뉴는 곧 판매합니다."),
                    Candidate("candidate-2", "새소식 안내입니다", "근거 없는 내용을 충분히 길게 작성했습니다."),
                    Candidate("candidate-3", "새소식 안내입니다", "근거 없는 내용을 충분히 길게 작성했습니다."),
                )

        service = DraftGenerationService(self.repository, BadGenerator())
        with self.assertRaises(GeneratedCandidateError):
            service.generate(self.request())

    def test_service_rejects_fact_plus_unsupported_claim(self):
        class UnsupportedClaimGenerator:
            def generate(self, request):
                facts = " ".join(fact.text for fact in request.facts)
                return tuple(
                    Candidate(f"candidate-{index}", title, f"안내드립니다. {facts} 매일 무료 증정합니다.")
                    for index, title in enumerate(TemplateCandidateGenerator._TITLES, start=1)
                )

        service = DraftGenerationService(self.repository, UnsupportedClaimGenerator())
        with self.assertRaisesRegex(GeneratedCandidateError, "unsupported content"):
            service.generate(self.request())

    def test_service_normalizes_invalid_candidate_types_to_domain_error(self):
        class InvalidTypeGenerator:
            def generate(self, request):
                valid = TemplateCandidateGenerator().generate(request)
                return (Candidate(1, valid[0].title, valid[0].body), valid[1], valid[2])

        service = DraftGenerationService(self.repository, InvalidTypeGenerator())
        with self.assertRaises(GeneratedCandidateError):
            service.generate(self.request())

    def test_forbidden_terms_use_nfkc_normalization(self):
        value = self.value | {"forbidden_terms": ["ABC"]}

        class CompatibilityVariantGenerator:
            def generate(self, request):
                facts = " ".join(fact.text for fact in request.facts)
                return tuple(
                    Candidate(f"candidate-{index}", title, f"{prefix} {facts} ＡＢＣ")
                    for index, (title, prefix) in enumerate(
                        zip(TemplateCandidateGenerator._TITLES, TemplateCandidateGenerator._PREFIXES), start=1
                    )
                )

        service = DraftGenerationService(self.repository, CompatibilityVariantGenerator())
        with self.assertRaisesRegex(GeneratedCandidateError, "forbidden"):
            service.generate(DraftGenerationRequest.from_dict(value))

    def test_request_rejects_oversized_materials_and_excessive_counts(self):
        oversized = self.value | {
            "source_materials": [{"source_id": "user-material-1", "text": "가" * 20001}],
            "facts": [{"fact_id": "fact-1", "text": "가", "source_ids": ["user-material-1"]}],
        }
        with self.assertRaises(EvidenceValidationError):
            DraftGenerationRequest.from_dict(oversized)

        excessive = self.value | {
            "source_materials": [
                {"source_id": f"source-{index}", "text": "확인된 사실입니다."} for index in range(21)
            ],
            "facts": [{"fact_id": "fact-1", "text": "확인된 사실입니다.", "source_ids": ["source-0"]}],
        }
        with self.assertRaises(EvidenceValidationError):
            DraftGenerationRequest.from_dict(excessive)

    def test_service_rejects_any_candidate_count_other_than_three(self):
        class TwoCandidateGenerator:
            def generate(self, request):
                return TemplateCandidateGenerator().generate(request)[:2]

        service = DraftGenerationService(self.repository, TwoCandidateGenerator())
        with self.assertRaisesRegex(GeneratedCandidateError, "exactly three"):
            service.generate(self.request())
        with self.repository._connect() as connection:
            count = connection.execute("SELECT COUNT(*) FROM draft_generations").fetchone()[0]
        self.assertEqual(count, 0)

    def test_generation_snapshot_does_not_persist_source_material_text(self):
        service = DraftGenerationService(self.repository, TemplateCandidateGenerator())
        generated = service.generate(self.request())
        with self.repository._connect() as connection:
            row = connection.execute(
                "SELECT request_json FROM draft_generations WHERE generation_id=?",
                (generated["generation_id"],),
            ).fetchone()
        snapshot = json.loads(row["request_json"])
        self.assertEqual(snapshot["source_materials"], [{"source_id": "user-material-1"}])
        self.assertEqual(snapshot["facts"][0]["text"], "여름 신메뉴는 7월 1일부터 판매합니다.")

    def test_selected_candidate_is_saved_once_as_existing_draft(self):
        service = DraftGenerationService(self.repository, TemplateCandidateGenerator())
        generated = service.generate(self.request())
        self.assertEqual(len(generated["candidates"]), 3)

        selected = service.select(generated["generation_id"], "candidate-2")
        stored = self.repository.get(selected["draft_id"])
        expected = generated["candidates"][1]
        self.assertEqual(stored["state"], "DRAFT")
        self.assertEqual(stored["store_id"], "store-1")
        self.assertEqual(stored["title"], expected["title"])
        self.assertEqual(stored["body"], expected["body"])
        self.assertEqual(stored["image_paths"], [])
        self.assertIsNone(stored["publish_at"])

        with self.assertRaises(InvalidTransitionError):
            service.select(generated["generation_id"], "candidate-1")

    def test_selection_rolls_back_draft_when_generation_update_fails(self):
        service = DraftGenerationService(self.repository, TemplateCandidateGenerator())
        generated = service.generate(self.request())
        with self.repository._connect() as connection:
            connection.execute(
                """
                CREATE TRIGGER fail_generation_update
                BEFORE UPDATE ON draft_generations
                BEGIN
                    SELECT RAISE(ABORT, 'forced update failure');
                END
                """
            )

        with self.assertRaises(sqlite3.DatabaseError):
            service.select(generated["generation_id"], "candidate-1")

        with self.repository._connect() as connection:
            draft_count = connection.execute("SELECT COUNT(*) FROM drafts").fetchone()[0]
            state = connection.execute(
                "SELECT state FROM draft_generations WHERE generation_id=?", (generated["generation_id"],)
            ).fetchone()["state"]
        self.assertEqual(draft_count, 0)
        self.assertEqual(state, "GENERATED")

    def test_unknown_candidate_does_not_create_draft(self):
        service = DraftGenerationService(self.repository, TemplateCandidateGenerator())
        generated = service.generate(self.request())
        with self.assertRaises(KeyError):
            service.select(generated["generation_id"], "missing")
        with self.repository._connect() as connection:
            count = connection.execute("SELECT COUNT(*) FROM drafts").fetchone()[0]
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
