import unittest

from naver_place_news.monthly_calendar import (
    IdentityNotConfirmedError,
    MonthlyCalendarRequest,
    MonthlyPreviewGenerator,
)
from naver_place_news.store_research import claim_id_for


class MonthlyCalendarTests(unittest.TestCase):
    def setUp(self):
        self.identity = {
            "research_id": "1" * 64,
            "owner_facts_revision": None,
            "public_place_id": "1234567890",
            "canonical_url": "https://m.place.naver.com/restaurant/1234567890/home",
            "observed_at_utc": "2026-07-23T00:00:00Z",
            "display_name": "해봄식당",
            "category": "한식",
            "description": "제철 채소와 집밥 메뉴를 준비합니다.",
            "address": "서울시 종로구 한길 1",
            "offerings": ["제철 비빔밥", "된장찌개"],
            "source_claims": [
                {"field": "NAME", "text": "해봄식당", "source_url": "https://m.place.naver.com/restaurant/1234567890/home", "evidence_type": "PUBLIC_PAGE"},
                {"field": "CATEGORY", "text": "한식", "source_url": "https://m.place.naver.com/restaurant/1234567890/home", "evidence_type": "PUBLIC_PAGE"},
                {"field": "DESCRIPTION", "text": "제철 채소와 집밥 메뉴를 준비합니다.", "source_url": "https://m.place.naver.com/restaurant/1234567890/home", "evidence_type": "PUBLIC_PAGE"},
                {"field": "ADDRESS", "text": "서울시 종로구 한길 1", "source_url": "https://m.place.naver.com/restaurant/1234567890/home", "evidence_type": "PUBLIC_PAGE"},
                {"field": "OFFERING", "text": "제철 비빔밥", "source_url": "https://m.place.naver.com/restaurant/1234567890/home", "evidence_type": "PUBLIC_PAGE"},
                {"field": "OFFERING", "text": "된장찌개", "source_url": "https://m.place.naver.com/restaurant/1234567890/home", "evidence_type": "PUBLIC_PAGE"},
            ],
            "identity_keywords": ["한식", "제철 비빔밥", "된장찌개"],
            "tone": "담백하고 친근하게",
            "status": "NEEDS_CONFIRMATION",
            "confirmed": True,
        }
        for claim in self.identity["source_claims"]:
            claim["claim_id"] = claim_id_for(claim["field"], claim["text"], claim["source_url"])

    def request(self, **changes):
        value = {
            "identity": self.identity,
            "start_month": "2026-11",
            "forbidden_terms": ["최고", "무조건", "전문가가 인정한"],
        }
        value.update(changes)
        return MonthlyCalendarRequest.from_dict(value)

    def test_rejects_unconfirmed_identity_unknown_keys_and_invalid_month(self):
        with self.assertRaises(IdentityNotConfirmedError):
            self.request(identity=self.identity | {"confirmed": False})
        with self.assertRaises(ValueError):
            MonthlyCalendarRequest.from_dict(
                {"identity": self.identity, "start_month": "2026-11", "forbidden_terms": [], "extra": True}
            )
        with self.assertRaises(ValueError):
            self.request(start_month="2026-13")
        with self.assertRaises(ValueError):
            self.request(start_month="2026-1")
        for invalid in ("0000-01", "２０２６-11", "9999-11", "9999-12"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.request(start_month=invalid)

    def test_requires_grounded_name_category_and_source_claims(self):
        with self.assertRaises(ValueError):
            self.request(identity=self.identity | {"display_name": ""})
        with self.assertRaises(ValueError):
            self.request(identity=self.identity | {"category": ""})
        with self.assertRaises(ValueError):
            self.request(identity=self.identity | {"source_claims": []})

    def test_accepts_claim_source_urls_from_the_same_place_id_on_approved_hosts(self):
        source_url = "https://pcmap.place.naver.com/restaurant/1234567890/home"
        mixed_host_claims = [dict(claim) for claim in self.identity["source_claims"]]
        mixed_host_claims[2]["source_url"] = source_url
        mixed_host_claims[2]["claim_id"] = claim_id_for(
            mixed_host_claims[2]["field"], mixed_host_claims[2]["text"], source_url
        )

        request = self.request(identity=self.identity | {"source_claims": mixed_host_claims})

        self.assertEqual(request.identity.public_place_id, "1234567890")
        self.assertTrue(
            any(claim.source_url == source_url for claim in request.identity.source_claims)
        )

    def test_rejects_foreign_store_claim_and_tampered_claim_id(self):
        foreign_url = "https://m.place.naver.com/restaurant/9999999999/home"
        foreign_claims = [dict(claim) for claim in self.identity["source_claims"]]
        foreign_claims[0]["source_url"] = foreign_url
        foreign_claims[0]["claim_id"] = claim_id_for(
            foreign_claims[0]["field"], foreign_claims[0]["text"], foreign_url
        )
        with self.assertRaisesRegex(ValueError, "same store"):
            self.request(identity=self.identity | {"source_claims": foreign_claims})

        tampered_claims = [dict(claim) for claim in self.identity["source_claims"]]
        tampered_claims[0]["claim_id"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "claim_id"):
            self.request(identity=self.identity | {"source_claims": tampered_claims})

        wrong_evidence_claims = [dict(claim) for claim in self.identity["source_claims"]]
        wrong_evidence_claims[0]["evidence_type"] = "OWNER_FACTS"
        wrong_evidence_claims[0]["claim_id"] = claim_id_for(
            wrong_evidence_claims[0]["field"],
            wrong_evidence_claims[0]["text"],
            wrong_evidence_claims[0]["source_url"],
            "OWNER_FACTS",
        )
        with self.assertRaisesRegex(ValueError, "evidence_type"):
            self.request(identity=self.identity | {"source_claims": wrong_evidence_claims})

    def test_generates_twelve_months_and_three_required_styles_across_year_boundary(self):
        result = MonthlyPreviewGenerator().generate(self.request())

        self.assertEqual(result["scope"], "PREVIEW_ONLY")
        self.assertEqual(
            [month["year_month"] for month in result["months"]],
            [
                "2026-11",
                "2026-12",
                "2027-01",
                "2027-02",
                "2027-03",
                "2027-04",
                "2027-05",
                "2027-06",
                "2027-07",
                "2027-08",
                "2027-09",
                "2027-10",
            ],
        )
        self.assertEqual(len(result["months"]), 12)
        required = {"FRIENDLY", "INFORMATIONAL", "CALL_TO_ACTION"}
        all_ids = []
        for month in result["months"]:
            self.assertEqual({candidate["style"] for candidate in month["candidates"]}, required)
            self.assertEqual(len(month["candidates"]), 3)
            for candidate in month["candidates"]:
                all_ids.append(candidate["candidate_id"])
                self.assertTrue(5 <= len(candidate["title"]) <= 40)
                self.assertTrue(10 <= len(candidate["body"]) <= 1000)
                self.assertTrue(candidate["facts_used"])
                self.assertTrue(all(len(claim_id) == 64 for claim_id in candidate["facts_used"]))
                self.assertTrue(candidate["operator_checks"])
        self.assertEqual(len(set(all_ids)), 36)

    def test_candidates_stay_within_confirmed_facts_and_avoid_ai_hype(self):
        result = MonthlyPreviewGenerator().generate(self.request())
        text = " ".join(
            candidate["title"] + " " + candidate["body"]
            for month in result["months"]
            for candidate in month["candidates"]
        )
        for forbidden in ("최고", "무조건", "전문가가 인정한", "할인", "무료", "놀라운", "특별한 경험", "많은 분들이"):
            self.assertNotIn(forbidden, text)
        self.assertIn("해봄식당", text)
        self.assertIn("한식", text)
        self.assertIn("제철 채소와 집밥 메뉴를 준비합니다.", text)
        self.assertIn("제철 비빔밥", text)
        self.assertIn("서울시 종로구 한길 1", text)

    def test_tone_changes_copy_and_keywords_prioritize_only_grounded_facts(self):
        warm_identity = self.identity | {
            "identity_keywords": ["된장찌개"],
            "tone": "따뜻하고 친근하게",
        }
        formal_identity = self.identity | {
            "identity_keywords": ["된장찌개"],
            "tone": "정중하고 차분하게",
        }
        warm = MonthlyPreviewGenerator().generate(self.request(identity=warm_identity))
        formal = MonthlyPreviewGenerator().generate(self.request(identity=formal_identity))
        warm_text = " ".join(candidate["body"] for month in warm["months"] for candidate in month["candidates"])
        formal_text = " ".join(candidate["body"] for month in formal["months"] for candidate in month["candidates"])
        self.assertNotEqual(warm_text, formal_text)
        self.assertEqual(warm["months"][1]["theme"], "대표 상품·서비스")
        self.assertTrue(all("된장찌개" in candidate["body"] for candidate in warm["months"][1]["candidates"]))
        self.assertNotIn("따뜻하고 친근하게", warm_text)

    def test_korean_object_particles_match_the_final_syllable(self):
        identity = self.identity | {
            "identity_keywords": ["된장찌개"],
            "tone": "친근하고 따뜻하게",
        }
        result = MonthlyPreviewGenerator().generate(self.request(identity=identity))
        text = " ".join(
            candidate["body"]
            for month in result["months"]
            for candidate in month["candidates"]
        )
        self.assertNotIn("된장찌개을", text)
        self.assertNotIn("찾아오는 길를", text)
        self.assertIn("된장찌개를", text)
        self.assertIn("찾아오는 길을", text)

    def test_sparse_identity_keeps_twelve_months_distinct_without_internal_ai_phrases(self):
        sparse = self.identity | {
            "description": "",
            "address": "",
            "offerings": [],
            "identity_keywords": ["한식"],
            "source_claims": self.identity["source_claims"][:2],
        }
        result = MonthlyPreviewGenerator().generate(self.request(identity=sparse))
        themes = [month["theme"] for month in result["months"]]
        friendly_bodies = [month["candidates"][0]["body"] for month in result["months"]]
        self.assertEqual(len(themes), 12)
        self.assertGreaterEqual(len(set(themes)), 6)
        self.assertEqual(len(set(friendly_bodies)), 12)
        combined = " ".join(friendly_bodies)
        self.assertNotIn("확인된 공개 정보를 기준으로", combined)
        self.assertNotIn("방문 전 최신 매장 정보를 다시 확인", combined)

    def test_candidate_grounding_rejects_unknown_or_unused_claim_ids(self):
        request = self.request()
        identity = request.identity
        claim_map = {claim.claim_id: claim.text for claim in identity.source_claims}
        candidate = MonthlyPreviewGenerator()._candidate(
            identity,
            "2026-11",
            "매장 이야기",
            identity.source_claims[:3],
            "FRIENDLY",
        )
        candidates = [dict(candidate, style=style) for style in ("FRIENDLY", "INFORMATIONAL", "CALL_TO_ACTION")]
        candidates[0]["facts_used"] = ["f" * 64]
        with self.assertRaisesRegex(ValueError, "ground"):
            MonthlyPreviewGenerator()._validate_candidates(candidates, (), claim_map)

    def test_rejects_forbidden_term_that_appears_in_generated_copy(self):
        request = self.request(forbidden_terms=["해봄식당"])
        with self.assertRaisesRegex(ValueError, "forbidden"):
            MonthlyPreviewGenerator().generate(request)

    def test_human_writing_policy_rejects_korean_cliches_and_ai_artifacts(self):
        generator = MonthlyPreviewGenerator()
        for phrase in ("많은 사랑 부탁드립니다", "특별한 경험", "경험해 보세요", "선사합니다", "꼭 방문", "풍부한"):
            candidates = [
                {
                    "style": style,
                    "title": "7월 해봄식당 안내",
                    "body": f"해봄식당 소식입니다. {phrase}",
                }
                for style in ("FRIENDLY", "INFORMATIONAL", "CALL_TO_ACTION")
            ]
            with self.subTest(phrase=phrase), self.assertRaises(ValueError):
                generator._validate_candidates(candidates, ())


if __name__ == "__main__":
    unittest.main()
