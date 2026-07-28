from __future__ import annotations

import json
import unittest

from naver_place_news.browser_capture import (
    BROWSER_CAPTURE_CONTRACT_VERSION,
    BrowserCaptureDisabled,
    BrowserCaptureLimitExceeded,
    BrowserNetworkExtractor,
    BrowserNetworkResearchService,
    DisabledBrowserCaptureAdapter,
    canonical_browser_capture_url,
)
from naver_place_news.store_research import InvalidPublicPlaceUrl


TARGET_ID = "987654321"
OTHER_ID = "111222333"
TARGET_URL = f"https://map.naver.com/p/entry/place/{TARGET_ID}"


def exchange(request_body, response_body, *, request_id="req-1"):
    return {
        "request_id": request_id,
        "request_url": "https://pcmap-api.place.naver.com/graphql",
        "method": "POST",
        "status": 200,
        "mime_type": "application/json",
        "request_body": request_body,
        "response_body": response_body,
    }


class BrowserCaptureUrlTests(unittest.TestCase):
    def test_accepts_only_exact_map_place_route_and_strips_query(self):
        self.assertEqual(
            canonical_browser_capture_url(f"{TARGET_URL}?c=15.00,0,0,0,dh"),
            TARGET_URL,
        )

        rejected = (
            f"http://map.naver.com/p/entry/place/{TARGET_ID}",
            f"https://m.place.naver.com/place/{TARGET_ID}",
            f"https://map.naver.com/p/entry/place/{TARGET_ID}/home",
            f"https://map.naver.com/p/entry/place/{TARGET_ID}/",
            f"https://map.naver.com/p/entry/place/%2F{TARGET_ID}",
            f"https://map.naver.com/p/entry//place/{TARGET_ID}",
            f"https://map.naver.com/p/entry/place/{TARGET_ID}#",
            f"https://map.naver.com/p/entry/place/{TARGET_ID}\n",
            f"https://map.naver.com/p/entry/place/{TARGET_ID}\t",
            f"https://user@map.naver.com/p/entry/place/{TARGET_ID}",
            f"https://map.naver.com:443/p/entry/place/{TARGET_ID}",
            "https://map.naver.com/p/entry/place/not-a-number",
        )
        for raw in rejected:
            with self.subTest(raw=raw), self.assertRaises(InvalidPublicPlaceUrl):
                canonical_browser_capture_url(raw)


class BrowserNetworkExtractorTests(unittest.TestCase):
    def setUp(self):
        self.extractor = BrowserNetworkExtractor()

    def test_exact_place_scope_and_batch_index_binding(self):
        request = [
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {"operationName": "SyntheticIdentity", "variables": {"placeId": "111222333"}},
        ]
        response = [
            {
                "data": {
                    "place": {
                        "placeId": TARGET_ID,
                        "name": "합성 대상 매장",
                        "category": "합성 업종",
                        "description": "합성 업체 소개",
                        "roadAddress": "합성시 검증로 1",
                        "menus": [{"name": "합성 메뉴"}],
                    }
                }
            },
            {
                "data": {
                    "place": {
                        "placeId": "111222333",
                        "name": "다른 합성 매장",
                        "category": "다른 업종",
                    }
                }
            },
        ]

        result = self.extractor.extract(TARGET_URL, [exchange(request, response)]).to_dict()

        self.assertEqual(result["contract_version"], BROWSER_CAPTURE_CONTRACT_VERSION)
        self.assertEqual(result["capture_mode"], "SYNTHETIC")
        self.assertEqual(result["mapping_status"], "UNVERIFIED")
        self.assertEqual(result["status"], "OWNER_CONFIRMATION_REQUIRED")
        self.assertEqual(result["public_place_id"], TARGET_ID)
        self.assertEqual(result["identity"]["display_name"], "합성 대상 매장")
        self.assertEqual(result["identity"]["description"], "합성 업체 소개")
        self.assertEqual(
            result["identity"]["source_class"],
            "BROWSER_OBSERVED_IDENTITY_CANDIDATE",
        )
        self.assertEqual(result["identity"]["offerings"], ["합성 메뉴"])
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("다른 합성 매장", serialized)
        self.assertIn("OTHER_PLACE_SCOPE", {item["reason"] for item in result["excluded"]})

    def test_misaligned_batch_is_rejected_without_using_response_values(self):
        request = [
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
        ]
        response = [
            {"data": {"place": {"placeId": TARGET_ID, "name": "사용하면 안 되는 값"}}}
        ]

        result = self.extractor.extract(TARGET_URL, [exchange(request, response)]).to_dict()

        self.assertEqual(result["identity"]["display_name"], "")
        self.assertEqual(
            result["excluded"],
            [{"reason": "BATCH_LENGTH_MISMATCH", "count": 1}],
        )
        self.assertNotIn("사용하면 안 되는 값", json.dumps(result, ensure_ascii=False))

    def test_sensitive_fields_drop_the_operation_and_never_emit_values(self):
        secret = "synthetic-secret-must-not-leak"
        request = {
            "operationName": "SyntheticIdentity",
            "variables": {"placeId": TARGET_ID},
        }
        response = {
            "data": {
                "place": {
                    "placeId": TARGET_ID,
                    "name": "민감정보와 함께라서 제외",
                    "authorization": secret,
                }
            }
        }

        result = self.extractor.extract(TARGET_URL, [exchange(request, response)]).to_dict()
        serialized = json.dumps(result, ensure_ascii=False)

        self.assertEqual(result["identity"]["display_name"], "")
        self.assertNotIn(secret, serialized)
        self.assertNotIn("민감정보와 함께라서 제외", serialized)
        self.assertIn("SENSITIVE_FIELD", {item["reason"] for item in result["excluded"]})

    def test_excludes_individual_reviews_but_keeps_aggregate_labels(self):
        request = {
            "operationName": "SyntheticReviewSummary",
            "variables": {"placeId": TARGET_ID},
        }
        response = {
            "data": {
                "visitorReviewStats": {
                    "placeId": TARGET_ID,
                    "businessId": TARGET_ID,
                    "analysis": {
                        "themes": [
                            {"label": "합성 집계 키워드", "count": 12},
                        ]
                    },
                    "score": 4.7,
                },
                "visitorReviews": {
                    "items": [
                        {"nickname": "개별 사용자", "body": "개별 후기 본문"},
                    ]
                },
            }
        }

        result = self.extractor.extract(TARGET_URL, [exchange(request, response)]).to_dict()
        serialized = json.dumps(result, ensure_ascii=False)

        self.assertEqual(
            result["review_aggregate_candidates"],
            [
                {
                    "label": "합성 집계 키워드",
                    "count": 12,
                    "source_class": "REVIEW_AGGREGATE",
                }
            ],
        )
        self.assertNotIn("개별 사용자", serialized)
        self.assertNotIn("개별 후기 본문", serialized)
        self.assertIn("INDIVIDUAL_REVIEW_EXCLUDED", {item["reason"] for item in result["excluded"]})

    def test_non_public_id_fields_are_not_treated_as_place_id_scope(self):
        result = self.extractor.extract(
            TARGET_URL,
            [
                exchange(
                    {"variables": {"businessId": TARGET_ID}},
                    {"data": {"place": {"placeId": TARGET_ID, "name": "노출 금지"}}},
                )
            ],
        ).to_dict()

        self.assertEqual(result["identity"]["display_name"], "")
        self.assertIn("UNSCOPED_OPERATION", {item["reason"] for item in result["excluded"]})

    def test_score_like_values_are_unknown_candidates_not_identity_facts(self):
        request = {
            "operationName": "SyntheticIdentity",
            "variables": {"placeId": TARGET_ID},
        }
        response = {
            "data": {
                "place": {
                    "placeId": TARGET_ID,
                    "name": "합성 대상",
                    "recommendationScore": 0.93,
                }
            }
        }

        result = self.extractor.extract(TARGET_URL, [exchange(request, response)]).to_dict()

        self.assertEqual(result["identity"]["display_name"], "합성 대상")
        self.assertEqual(
            result["score_like_unknown"],
            [
                {
                    "kind": "SCORE",
                    "value": 0.93,
                    "source_class": "SCORE_LIKE_UNKNOWN",
                }
            ],
        )
        self.assertNotIn("recommendationScore", result["identity"])

    def test_raw_capture_retention_is_always_false(self):
        result = self.extractor.extract(TARGET_URL, []).to_dict()
        self.assertEqual(
            result["retention"],
            {
                "raw_request_persisted": False,
                "raw_response_persisted": False,
                "har_persisted": False,
            },
        )
        self.assertEqual(result["status"], "OWNER_CONFIRMATION_REQUIRED")

    def test_nested_menu_name_is_not_misclassified_as_store_name(self):
        result = self.extractor.extract(
            TARGET_URL,
            [
                exchange(
                    {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                    {
                        "data": {
                            "place": {
                                "placeId": TARGET_ID,
                                "name": "정확한 매장명",
                                "category": "한식",
                                "menus": [{"name": "대표 메뉴"}],
                            }
                        }
                    },
                )
            ],
        )

        self.assertEqual(result.identity["display_name"], "정확한 매장명")
        self.assertEqual(result.identity["offerings"], ("대표 메뉴",))
        self.assertNotIn(
            "AMBIGUOUS_IDENTITY",
            {item["reason"] for item in result.excluded},
        )

    def test_conflicting_identity_aliases_in_one_response_clear_all_candidates(self):
        conflicts = (
            ("name", "displayName"),
            ("category", "categoryName"),
            ("description", "introduction"),
            ("roadAddress", "address"),
        )
        for first_key, second_key in conflicts:
            with self.subTest(first_key=first_key, second_key=second_key):
                place = {
                    "placeId": TARGET_ID,
                    "name": "매장명",
                    "category": "한식",
                    "description": "공개 소개",
                    "roadAddress": "검증로 1",
                    "menus": [{"name": "대표 메뉴"}],
                }
                place[first_key] = "첫 값"
                place[second_key] = "충돌 값"
                result = self.extractor.extract(
                    TARGET_URL,
                    [
                        exchange(
                            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                            {"data": {"place": place}},
                        )
                    ],
                )

                self.assertEqual(
                    result.identity,
                    {
                        "display_name": "",
                        "category": "",
                        "description": "",
                        "address": "",
                        "offerings": (),
                    },
                )
                self.assertEqual(result.service_news_candidates, ())
                self.assertEqual(result.review_aggregate_candidates, ())
                self.assertEqual(result.score_like_unknown, ())
                self.assertIn(
                    "AMBIGUOUS_IDENTITY",
                    {item["reason"] for item in result.excluded},
                )

    def test_equal_identity_aliases_in_one_response_are_not_ambiguous(self):
        place = {
            "placeId": TARGET_ID,
            "name": "동일 매장",
            "displayName": "동일 매장",
            "category": "한식",
            "categoryName": "한식",
            "description": "동일 소개",
            "introduction": "동일 소개",
            "roadAddress": "검증로 1",
            "address": "검증로 1",
        }
        result = self.extractor.extract(
            TARGET_URL,
            [
                exchange(
                    {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                    {"data": {"place": place}},
                )
            ],
        )

        self.assertEqual(result.identity["display_name"], "동일 매장")
        self.assertEqual(result.identity["category"], "한식")
        self.assertEqual(result.identity["description"], "동일 소개")
        self.assertEqual(result.identity["address"], "검증로 1")
        self.assertNotIn(
            "AMBIGUOUS_IDENTITY",
            {item["reason"] for item in result.excluded},
        )

    def test_research_service_maps_only_service_candidates_to_offerings(self):
        class MixedCandidateAdapter:
            synthetic_only = True

            def capture(self, place_url):
                return [
                    exchange(
                        {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                        {
                            "data": {
                                "place": {
                                    "placeId": TARGET_ID,
                                    "name": "정확한 매장명",
                                    "category": "한식",
                                    "services": [{"label": "포장"}],
                                    "coupons": [{"title": "여름 쿠폰"}],
                                    "news": [{"title": "휴무 소식"}],
                                },
                            }
                        },
                    )
                ]

        preview = BrowserNetworkResearchService(adapter=MixedCandidateAdapter()).research(TARGET_URL)

        self.assertEqual(preview["identity"]["offerings"], ["포장"])
        self.assertEqual(
            [item["kind"] for item in preview["capture_summary"]["service_news_candidates"]],
            ["SERVICES", "COUPONS", "NEWS"],
        )


class DisabledAdapterTests(unittest.TestCase):
    def test_live_capture_is_disabled_by_default(self):
        adapter = DisabledBrowserCaptureAdapter()
        with self.assertRaisesRegex(BrowserCaptureDisabled, "CAPTURE_DISABLED"):
            adapter.capture(TARGET_URL)

    def test_live_marked_adapter_is_blocked_before_it_can_run(self):
        class LiveMarkedAdapter:
            live_capture_enabled = True

            def __init__(self):
                self.called = False

            def capture(self, place_url):
                self.called = True
                raise AssertionError("live adapter must not run in V1")

        adapter = LiveMarkedAdapter()
        service = BrowserNetworkResearchService(adapter=adapter)

        with self.assertRaisesRegex(BrowserCaptureDisabled, "CAPTURE_DISABLED"):
            service.research(TARGET_URL)
        self.assertFalse(adapter.called)

    def test_non_boolean_live_markers_are_blocked_before_capture(self):
        for marker in (1, 0, None, "false"):
            with self.subTest(marker=marker):
                class MalformedMarkerAdapter:
                    synthetic_only = True
                    live_capture_enabled = marker

                    def __init__(self):
                        self.called = False

                    def capture(self, place_url):
                        self.called = True
                        return []

                adapter = MalformedMarkerAdapter()
                with self.assertRaisesRegex(BrowserCaptureDisabled, "CAPTURE_DISABLED"):
                    BrowserNetworkResearchService(adapter=adapter).research(TARGET_URL)
                self.assertFalse(adapter.called)

    def test_unmarked_adapter_is_blocked_before_it_can_run(self):
        class UnmarkedAdapter:
            def __init__(self):
                self.called = False

            def capture(self, place_url):
                self.called = True
                return []

        adapter = UnmarkedAdapter()

        with self.assertRaisesRegex(BrowserCaptureDisabled, "CAPTURE_DISABLED"):
            BrowserNetworkResearchService(adapter=adapter).research(TARGET_URL)
        self.assertFalse(adapter.called)


class BrowserNetworkExtractorThreatTests(unittest.TestCase):
    @staticmethod
    def exchange(request_body, response_body, **changes):
        value = {
            "request_id": "threat-request",
            "request_url": "https://pcmap-api.place.naver.com/graphql",
            "method": "POST",
            "status": 200,
            "mime_type": "application/json",
            "request_body": request_body,
            "response_body": response_body,
        }
        value.update(changes)
        return value

    def test_unapproved_response_host_is_rejected_before_parsing(self):
        captured = self.exchange(
            {"variables": {"placeId": TARGET_ID}},
            {"data": {"place": {"placeId": TARGET_ID, "name": "노출 금지"}}},
            request_url="https://evil.example/graphql",
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])

        self.assertEqual(result.identity["display_name"], "")
        self.assertEqual(result.excluded[0]["reason"], "MALFORMED_EXCHANGE")

    def test_approved_host_with_unapproved_path_is_rejected_before_parsing(self):
        captured = self.exchange(
            {"variables": {"placeId": TARGET_ID}},
            {"data": {"place": {"placeId": TARGET_ID, "name": "노출 금지"}}},
            request_url="https://pcmap-api.place.naver.com/not-graphql",
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])

        self.assertEqual(result.identity["display_name"], "")
        self.assertEqual(result.excluded[0]["reason"], "MALFORMED_EXCHANGE")

    def test_response_endpoint_requires_exact_raw_url_without_controls_or_delimiters(self):
        invalid_urls = (
            "https://pcmap-api.place.naver.com/gr\naphql",
            "https://pcmap-api.place.naver.com/gr\taphql",
            "https://pcmap-api.place.naver.com/graphql?",
            "https://pcmap-api.place.naver.com/graphql#",
        )
        for index, request_url in enumerate(invalid_urls):
            with self.subTest(request_url=repr(request_url)):
                captured = self.exchange(
                    {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                    {"data": {"place": {"placeId": TARGET_ID, "name": "노출 금지"}}},
                    request_url=request_url,
                    request_id=f"raw-url-{index}",
                )
                result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
                self.assertEqual(result.identity["display_name"], "")
                self.assertEqual(result.excluded[0]["reason"], "MALFORMED_EXCHANGE")

    def test_duplicate_request_id_is_not_merged(self):
        first = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {"data": {"place": {"placeId": TARGET_ID, "name": "첫 응답"}}},
        )
        second = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {"data": {"place": {"placeId": TARGET_ID, "name": "두 번째 응답"}}},
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [first, second])

        self.assertEqual(result.identity["display_name"], "첫 응답")
        self.assertIn("DUPLICATE_REQUEST_ID", {item["reason"] for item in result.excluded})

    def test_sensitive_key_suffix_drops_entire_operation(self):
        secret = "synthetic-secret-must-not-escape"
        captured = self.exchange(
            {"variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "place": {
                        "placeId": TARGET_ID,
                        "name": "노출 금지",
                        "authToken": secret,
                    }
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
        encoded = json.dumps(result.to_dict(), ensure_ascii=False)

        self.assertEqual(result.identity["display_name"], "")
        self.assertIn("SENSITIVE_FIELD", {item["reason"] for item in result.excluded})
        self.assertNotIn(secret, encoded)

    def test_sensitive_key_prefix_or_embedded_marker_drops_entire_operation(self):
        for sensitive_key in ("secretValue", "metadataTokenPayload"):
            with self.subTest(sensitive_key=sensitive_key):
                captured = self.exchange(
                    {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                    {
                        "data": {
                            "place": {
                                "placeId": TARGET_ID,
                                "name": "노출 금지",
                                sensitive_key: "synthetic-secret-must-not-escape",
                            }
                        }
                    },
                    request_id=f"sensitive-{sensitive_key}",
                )
                result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
                self.assertEqual(result.identity["display_name"], "")
                self.assertIn("SENSITIVE_FIELD", {item["reason"] for item in result.excluded})

    def test_oversized_request_body_is_rejected_not_just_oversized_response(self):
        captured = self.exchange(
            {
                "variables": {"placeId": TARGET_ID},
                "padding": "x" * 2_000_001,
            },
            {"data": {"place": {"placeId": TARGET_ID, "name": "노출 금지"}}},
        )

        with self.assertRaisesRegex(BrowserCaptureLimitExceeded, "CAPTURE_LIMIT_EXCEEDED"):
            BrowserNetworkExtractor().extract(TARGET_URL, [captured])

    def test_oversized_duplicate_or_unapproved_exchange_discards_partial_candidates(self):
        first = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {"data": {"place": {"placeId": TARGET_ID, "name": "부분 후보"}}},
        )
        oversized_request = {
            "operationName": "SyntheticIdentity",
            "variables": {"placeId": TARGET_ID},
            "padding": "x" * 2_000_001,
        }
        terminal_exchanges = (
            self.exchange(
                oversized_request,
                {"data": {"place": {"placeId": TARGET_ID, "name": "중복"}}},
            ),
            self.exchange(
                oversized_request,
                {"data": {"place": {"placeId": TARGET_ID, "name": "잘못된 endpoint"}}},
                request_id="unapproved-oversized",
                request_url="https://evil.example/graphql",
            ),
        )

        for terminal_exchange in terminal_exchanges:
            with self.subTest(request_id=terminal_exchange["request_id"]):
                with self.assertRaisesRegex(
                    BrowserCaptureLimitExceeded,
                    "CAPTURE_LIMIT_EXCEEDED",
                ):
                    BrowserNetworkExtractor().extract(
                        TARGET_URL,
                        [first, terminal_exchange],
                    )

    def test_personal_content_alias_is_removed_before_candidate_extraction(self):
        captured = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "place": {"placeId": TARGET_ID, "name": "합성 매장"},
                    "userContents": {
                        "items": [{"title": "개별 사용자 제목", "rating": 5}]
                    },
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
        encoded = json.dumps(result.to_dict(), ensure_ascii=False)

        self.assertIn(
            "INDIVIDUAL_REVIEW_EXCLUDED",
            {item["reason"] for item in result.excluded},
        )
        self.assertNotIn("개별 사용자 제목", encoded)
        self.assertEqual(result.score_like_unknown, ())

    def test_business_id_subtree_cannot_replace_required_public_place_scope(self):
        captured = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "business": {"businessId": OTHER_ID, "name": "다른 업체"},
                    "services": [{"label": "다른 업체 서비스"}],
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
        encoded = json.dumps(result.to_dict(), ensure_ascii=False)

        self.assertEqual(result.identity["display_name"], "")
        self.assertEqual(result.service_news_candidates, ())
        self.assertIn("UNREGISTERED_OPERATION", {item["reason"] for item in result.excluded})
        self.assertNotIn("다른 업체", encoded)

    def test_place_id_scope_requires_exact_key_and_string_type(self):
        requests = (
            {"operationName": "SyntheticIdentity", "variables": {"place_id": TARGET_ID}},
            {"operationName": "SyntheticIdentity", "variables": {"placeId": int(TARGET_ID)}},
        )
        for index, request in enumerate(requests):
            with self.subTest(request=request):
                captured = self.exchange(
                    request,
                    {"data": {"place": {"placeId": TARGET_ID, "name": "노출 금지"}}},
                    request_id=f"scope-{index}",
                )
                result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
                self.assertEqual(result.identity["display_name"], "")

        alias_response = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {"data": {"place": {"place_id": TARGET_ID, "name": "별칭 노출 금지"}}},
            request_id="scope-response-alias",
        )
        alias_result = BrowserNetworkExtractor().extract(TARGET_URL, [alias_response])
        self.assertEqual(alias_result.identity["display_name"], "")
        self.assertEqual(alias_result.service_news_candidates, ())

    def test_unregistered_operation_and_schema_are_excluded(self):
        captured = self.exchange(
            {"operationName": "PrivateUnknownOperation", "variables": {"placeId": TARGET_ID}},
            {"data": {"place": {"placeId": TARGET_ID, "name": "노출 금지"}}},
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])

        self.assertEqual(result.identity["display_name"], "")
        self.assertIn("UNREGISTERED_OPERATION", {item["reason"] for item in result.excluded})
        self.assertEqual(result.to_dict()["excluded_counts"]["UNREGISTERED_OPERATION"], 1)
        self.assertNotIn("exchange_index", json.dumps(result.to_dict(), ensure_ascii=False))
        self.assertNotIn("operation_index", json.dumps(result.to_dict(), ensure_ascii=False))

    def test_reversed_batch_responses_never_cross_bind(self):
        captured = self.exchange(
            [
                {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                {"operationName": "SyntheticIdentity", "variables": {"placeId": OTHER_ID}},
            ],
            [
                {"data": {"place": {"placeId": OTHER_ID, "name": "OTHER_SENTINEL"}}},
                {"data": {"place": {"placeId": TARGET_ID, "name": "TARGET_SENTINEL"}}},
            ],
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])

        self.assertEqual(result.identity["display_name"], "")
        self.assertEqual(
            [item["reason"] for item in result.excluded],
            ["OTHER_PLACE_SCOPE", "OTHER_PLACE_SCOPE"],
        )

    def test_nested_generic_recommendation_cannot_become_target_identity(self):
        captured = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "place": {
                        "placeId": TARGET_ID,
                        "name": "TARGET_NAME",
                        "recommendations": {
                            "place": {
                                "id": OTHER_ID,
                                "name": "OTHER_NAME",
                                "services": [{"title": "OTHER_SERVICE"}],
                            }
                        },
                    }
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured]).to_dict()
        encoded = json.dumps(result, ensure_ascii=False)

        self.assertEqual(result["identity"]["display_name"], "TARGET_NAME")
        self.assertNotIn("OTHER_NAME", encoded)
        self.assertNotIn("OTHER_SERVICE", encoded)

    def test_identity_response_without_exact_place_id_cannot_emit_services(self):
        captured = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "place": {
                        "name": "scope 없는 매장",
                        "services": [{"title": "OTHER_BUSINESS_SERVICE"}],
                    }
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
        encoded = json.dumps(result.to_dict(), ensure_ascii=False)

        self.assertEqual(result.identity["display_name"], "")
        self.assertEqual(result.service_news_candidates, ())
        self.assertNotIn("OTHER_BUSINESS_SERVICE", encoded)

    def test_unscoped_service_news_sibling_is_never_emitted(self):
        captured = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "place": {"placeId": TARGET_ID, "name": "TARGET_NAME"},
                    "services": [{"title": "UNSCOPED_SIBLING_SENTINEL"}],
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
        encoded = json.dumps(result.to_dict(), ensure_ascii=False)

        self.assertEqual(result.identity["display_name"], "TARGET_NAME")
        self.assertEqual(result.service_news_candidates, ())
        self.assertNotIn("UNSCOPED_SIBLING_SENTINEL", encoded)
        self.assertIn(
            "UNSCOPED_PUBLIC_CANDIDATE",
            {item["reason"] for item in result.excluded},
        )

    def test_oversized_number_and_deep_tree_are_structurally_excluded(self):
        deep: dict[str, object] = {"score": 1}
        for _ in range(70):
            deep = {"nested": deep}
        request = {
            "operationName": "SyntheticIdentity",
            "variables": {"placeId": TARGET_ID},
        }
        captures = (
            self.exchange(
                request,
                {"data": {"place": {"placeId": TARGET_ID, "name": "HUGE", "score": 10**100}}},
                request_id="huge",
            ),
            self.exchange(
                request,
                {"data": {"place": {"placeId": TARGET_ID, "name": "DEEP", "metadata": deep}}},
                request_id="deep",
            ),
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, captures)

        self.assertEqual(result.identity["display_name"], "")
        self.assertEqual(
            [item["reason"] for item in result.excluded],
            ["MALFORMED_OPERATION", "MALFORMED_OPERATION"],
        )

    def test_review_aggregate_name_cannot_leak_identity_or_body(self):
        captured = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "place": {
                        "placeId": TARGET_ID,
                        "name": "정상 매장",
                        "reviewAccount": {
                            "name": "개별 리뷰 계정",
                            "services": [{"title": "개별 후기 본문"}],
                        },
                    }
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured]).to_dict()
        encoded = json.dumps(result, ensure_ascii=False)

        self.assertEqual(result["identity"]["display_name"], "정상 매장")
        self.assertNotIn("개별 리뷰 계정", encoded)
        self.assertNotIn("개별 후기 본문", encoded)

    def test_review_count_is_not_misclassified_as_individual_review(self):
        captured = self.exchange(
            {"operationName": "SyntheticReviewSummary", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "visitorReviewStats": {
                        "placeId": TARGET_ID,
                        "businessId": TARGET_ID,
                        "reviewCount": 2,
                        "analysis": {"themes": [{"label": "친절해요", "count": 2}]},
                    }
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])

        self.assertNotIn(
            "INDIVIDUAL_REVIEW_EXCLUDED",
            {item["reason"] for item in result.excluded},
        )
        self.assertEqual(result.review_aggregate_candidates[0]["label"], "친절해요")

    def test_review_aggregate_drops_nested_individual_item_container(self):
        captured = self.exchange(
            {"operationName": "SyntheticReviewSummary", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "visitorReviewStats": {
                        "placeId": TARGET_ID,
                        "businessId": TARGET_ID,
                        "reviewCount": 2,
                        "items": [{"body": "개별 후기 원문", "rating": 5}],
                    }
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
        encoded = json.dumps(result.to_dict(), ensure_ascii=False)

        self.assertIn("INDIVIDUAL_REVIEW_EXCLUDED", {item["reason"] for item in result.excluded})
        self.assertNotIn("개별 후기 원문", encoded)
        self.assertEqual(result.score_like_unknown, ())

    def test_review_aggregate_drops_whole_object_when_personal_field_collides(self):
        captured = self.exchange(
            {"operationName": "SyntheticReviewSummary", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "visitorReviewStats": {
                        "placeId": TARGET_ID,
                        "reviewCount": 2,
                        "analysis": {
                            "themes": [
                                {"label": "정상 집계", "count": 1},
                                {
                                    "nickname": "개별 사용자",
                                    "name": "PRIVATE_REVIEW_LABEL",
                                    "count": 1,
                                },
                            ]
                        },
                    }
                }
            },
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [captured])
        encoded = json.dumps(result.to_dict(), ensure_ascii=False)

        self.assertIn("INDIVIDUAL_REVIEW_EXCLUDED", {item["reason"] for item in result.excluded})
        self.assertIn("정상 집계", encoded)
        self.assertNotIn("PRIVATE_REVIEW_LABEL", encoded)
        self.assertNotIn("개별 사용자", encoded)

    def test_non_json_tuple_and_collection_scope_are_excluded(self):
        tuple_capture = self.exchange(
            {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
            {
                "data": {
                    "place": {
                        "placeId": TARGET_ID,
                        "name": "노출 금지",
                        "menus": ({"name": "tuple"},),
                    }
                }
            },
        )
        mixed_scope = self.exchange(
            {
                "operationName": "SyntheticIdentity",
                "variables": {"placeId": [TARGET_ID, "111222333"]},
            },
            {"data": {"place": {"placeId": TARGET_ID, "name": "노출 금지"}}},
            request_id="mixed-scope",
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, [tuple_capture, mixed_scope])

        self.assertEqual(result.identity["display_name"], "")
        self.assertIn("MALFORMED_OPERATION", {item["reason"] for item in result.excluded})
        self.assertIn("MIXED_PLACE_SCOPE", {item["reason"] for item in result.excluded})

    def test_custom_mapping_and_non_serializable_object_are_malformed_not_size_errors(self):
        class CustomMapping(dict):
            pass

        captures = (
            self.exchange(
                {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                CustomMapping(
                    {"data": {"place": {"placeId": TARGET_ID, "name": "CUSTOM_MAPPING"}}}
                ),
                request_id="custom-mapping",
            ),
            self.exchange(
                {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                {
                    "data": {
                        "place": {
                            "placeId": TARGET_ID,
                            "name": "NON_SERIALIZABLE",
                            "opaque": object(),
                        }
                    }
                },
                request_id="non-serializable",
            ),
        )

        result = BrowserNetworkExtractor().extract(TARGET_URL, captures)
        encoded = json.dumps(result.to_dict(), ensure_ascii=False)

        self.assertEqual(result.identity["display_name"], "")
        self.assertEqual(
            [item["reason"] for item in result.excluded],
            ["MALFORMED_OPERATION", "MALFORMED_OPERATION"],
        )
        self.assertNotIn("CUSTOM_MAPPING", encoded)
        self.assertNotIn("NON_SERIALIZABLE", encoded)

    def test_exchange_limit_discards_all_partial_candidates(self):
        captures = [
            self.exchange(
                {"operationName": "SyntheticIdentity", "variables": {"placeId": TARGET_ID}},
                {"data": {"place": {"placeId": TARGET_ID, "name": "부분 결과"}}},
                request_id=f"request-{index}",
            )
            for index in range(65)
        ]

        with self.assertRaisesRegex(BrowserCaptureLimitExceeded, "CAPTURE_LIMIT_EXCEEDED"):
            BrowserNetworkExtractor().extract(TARGET_URL, captures)


if __name__ == "__main__":
    unittest.main()
