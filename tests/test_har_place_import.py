import json
import unittest

from naver_place_news.har_place_import import (
    AmbiguousHarIdentity,
    HarPlaceImportService,
    HarScopeMismatch,
    InvalidHarInput,
)


TARGET_URL = "https://map.naver.com/p/entry/place/2058545204"


def _entry(response_body, *, business_id="11674061", status=200):
    return {
        "request": {
            "method": "GET",
            "url": f"https://new.smartplace.naver.com/api/refined-businesses/place-seq/{business_id}",
        },
        "response": {
            "status": status,
            "content": {
                "mimeType": "application/json",
                "text": json.dumps(response_body, ensure_ascii=False),
            },
        },
    }


def _target_response(*, name="해봄식당", category="한식", description="제철 재료로 음식을 준비합니다."):
    return {
        "placeSeq": "11674061",
        "smartplaceBusiness": {
            "id": "2058545204",
            "name": name,
            "categoryAlias": category,
            "description": description,
            "fullAddress": "서울시 종로구 한길 1",
            "detail": {
                "prices": [
                    {"name": "제철 비빔밥", "desc": "개별 메뉴 설명"},
                    {"name": "된장찌개"},
                ],
                "services": ["포장", {"name": "예약"}],
            },
        },
        "bookingBusinesses": [
            {
                "placeSeq": "11674061",
                "placeId": "2058545204",
                "name": "예약 상품",
                "serviceName": "단체 예약",
                "desc": "예약 상품 설명",
            },
            {
                "placeSeq": "11674061",
                "placeId": "2058545204",
                "name": "매장 대표 예약",
                "serviceName": name,
                "desc": "매장명과 같은 serviceName은 메뉴가 아닙니다.",
            },
        ],
    }


def _har(*entries):
    return json.dumps(
        {
            "log": {
                "version": "1.2",
                "creator": {"name": "fixture", "version": "1"},
                "entries": list(entries),
            }
        },
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


class HarPlaceImportTests(unittest.TestCase):
    def setUp(self):
        self.service = HarPlaceImportService(now=lambda: "2026-07-28T00:00:00Z")

    def test_exact_scope_extracts_only_five_owner_confirmation_fields(self):
        unrelated_review = {
            "request": {
                "method": "POST",
                "url": "https://pcmap-api.place.naver.com/graphql",
                "postData": {
                    "mimeType": "application/json",
                    "text": json.dumps(
                        {"operationName": "getReviews", "variables": {"input": {"placeId": "2058545204"}}}
                    ),
                },
            },
            "response": {
                "status": 200,
                "content": {
                    "mimeType": "application/json",
                    "text": json.dumps(
                        {
                            "data": {
                                "reviews": {
                                    "items": [
                                        {
                                            "nickname": "개인 작성자",
                                            "body": "개별 후기 원문",
                                            "title": "후기에서 가져오면 안 되는 값",
                                        }
                                    ]
                                }
                            }
                        },
                        ensure_ascii=False,
                    ),
                },
            },
        }
        ignored_transport = {
            "request": {"method": "GET", "url": "data:text/plain,ignored"},
            "response": {"status": 0, "content": {"mimeType": "text/plain", "text": "ignored"}},
        }

        result = self.service.research(TARGET_URL, _har(ignored_transport, unrelated_review, _entry(_target_response())))

        self.assertEqual(
            result["identity"],
            {
                "public_place_id": "2058545204",
                "canonical_url": TARGET_URL,
                "observed_at_utc": "2026-07-28T00:00:00Z",
                "display_name": "해봄식당",
                "category": "한식",
                "description": "제철 재료로 음식을 준비합니다.",
                "address": "서울시 종로구 한길 1",
                "offerings": ["제철 비빔밥", "된장찌개", "포장", "예약", "단체 예약"],
                "source_claims": [],
                "identity_keywords": ["한식", "제철 비빔밥", "된장찌개", "포장", "예약"],
                "tone": "담백하고 친근하게",
                "status": "OWNER_CONFIRMATION_REQUIRED",
            },
        )
        encoded = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("개인 작성자", encoded)
        self.assertNotIn("개별 후기", encoded)
        self.assertEqual(
            result["import_summary"]["retention"],
            {
                "raw_har_persisted": False,
                "raw_request_persisted": False,
                "raw_response_persisted": False,
            },
        )
        self.assertEqual(result["import_summary"]["target_scoped_response_count"], 1)

    def test_offerings_and_keywords_respect_owner_facts_limits(self):
        response = _target_response()
        response["smartplaceBusiness"]["detail"]["prices"] = [
            {"name": f"메뉴 {index}"} for index in range(1, 26)
        ]

        result = self.service.research(TARGET_URL, _har(_entry(response)))

        self.assertEqual(len(result["identity"]["offerings"]), 20)
        self.assertEqual(len(result["identity"]["identity_keywords"]), 5)
        self.assertGreater(result["import_summary"]["excluded_counts"]["OFFERING_LIMIT_TRUNCATED"], 0)

    def test_mixed_other_business_is_ignored_not_merged(self):
        other = _target_response(name="다른매장", category="카페")
        other["placeSeq"] = "999"
        other["smartplaceBusiness"]["id"] = "9999999999"
        result = self.service.research(
            TARGET_URL,
            _har(_entry(other, business_id="999"), _entry(_target_response())),
        )
        self.assertEqual(result["identity"]["display_name"], "해봄식당")
        self.assertEqual(result["identity"]["category"], "한식")

    def test_conflicting_target_identity_fails_closed(self):
        raw_har = _har(
            _entry(_target_response()),
            _entry(_target_response(name="충돌매장")),
        )
        with self.assertRaises(AmbiguousHarIdentity):
            self.service.research(TARGET_URL, raw_har)

    def test_duplicate_identical_target_identity_is_allowed(self):
        result = self.service.research(
            TARGET_URL,
            _har(_entry(_target_response()), _entry(_target_response())),
        )
        self.assertEqual(result["identity"]["display_name"], "해봄식당")
        self.assertEqual(result["import_summary"]["target_scoped_response_count"], 2)

    def test_missing_exact_target_scope_is_rejected(self):
        other = _target_response()
        other["smartplaceBusiness"]["id"] = "9999999999"
        with self.assertRaises(HarScopeMismatch):
            self.service.research(TARGET_URL, _har(_entry(other)))

    def test_malformed_or_nonfinite_har_is_rejected(self):
        for raw in (b"not-json", b'{"log":{"entries":[],"x":NaN}}'):
            with self.subTest(raw=raw):
                with self.assertRaises(InvalidHarInput):
                    self.service.research(TARGET_URL, raw)

    def test_malformed_base64_response_is_invalid_har(self):
        entry = _entry(_target_response())
        entry["response"]["content"]["encoding"] = "base64"
        entry["response"]["content"]["text"] = "not-base64!!!"
        with self.assertRaises(InvalidHarInput):
            self.service.research(TARGET_URL, _har(entry))

    def test_duplicate_json_keys_are_rejected_before_scope_extraction(self):
        with self.assertRaises(InvalidHarInput):
            self.service.research(TARGET_URL, b'{"log":{"entries":[]},"log":{"entries":[]}}')

        entry = _entry(_target_response())
        entry["response"]["content"]["text"] = (
            '{"placeSeq":"11674061","smartplaceBusiness":'
            '{"id":"999","id":"2058545204","name":"중복키","categoryAlias":"한식"}}'
        )
        with self.assertRaises(InvalidHarInput):
            self.service.research(TARGET_URL, _har(entry))

    def test_request_scope_rejects_url_smuggling_and_non_json_mime(self):
        urls = (
            "https://user@new.smartplace.naver.com/api/refined-businesses/place-seq/11674061",
            "https://new.smartplace.naver.com:443/api/refined-businesses/place-seq/11674061",
            "https://new.smartplace.naver.com/api/refined-businesses/place-seq/11674061?next=1",
            "https://new.smartplace.naver.com/api/refined-businesses/place-seq/11674061#fragment",
        )
        for url in urls:
            with self.subTest(url=url):
                entry = _entry(_target_response())
                entry["request"]["url"] = url
                with self.assertRaises(HarScopeMismatch):
                    self.service.research(TARGET_URL, _har(entry))

        entry = _entry(_target_response())
        entry["response"]["content"]["mimeType"] = "text/plain"
        with self.assertRaises(HarScopeMismatch):
            self.service.research(TARGET_URL, _har(entry))

    def test_direct_alias_conflict_in_same_response_fails_closed(self):
        response = _target_response()
        response["smartplaceBusiness"]["displayName"] = "충돌 별칭"
        with self.assertRaises(AmbiguousHarIdentity):
            self.service.research(TARGET_URL, _har(_entry(response)))


if __name__ == "__main__":
    unittest.main()
