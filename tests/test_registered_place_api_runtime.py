import json
import os
import tempfile
import unittest
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

from naver_place_news.registered_place_api_runtime import (
    RegisteredPlaceApiRuntimeClient,
    RuntimeRequest,
    load_default_registered_runtime,
)


class RegisteredPlaceApiRuntimeTests(unittest.TestCase):
    def test_default_runtime_loads_packaged_registry_outside_project_working_directory(self):
        original = Path.cwd()
        with tempfile.TemporaryDirectory(dir=".") as temporary:
            try:
                os.chdir(temporary)
                runtime = load_default_registered_runtime()
            finally:
                os.chdir(original)

        self.assertIsNotNone(runtime)
        self.assertEqual(len(runtime.templates), 2)

    def test_packaged_registry_matches_reviewed_source_registry(self):
        packaged = json.loads(
            files("naver_place_news")
            .joinpath("resources", "registered-public-place-api-template.json")
            .read_text(encoding="utf-8")
        )
        reviewed = json.loads(
            (Path(__file__).resolve().parents[1] / "var" / "registered-public-place-api-template.json").read_text(
                encoding="utf-8"
            )
        )

        self.assertEqual(packaged, reviewed)
        serialized = json.dumps(packaged, ensure_ascii=False).casefold()
        self.assertNotIn("authorization", serialized)
        self.assertNotIn("cookie", serialized)
        self.assertNotIn("token", serialized)

    def test_runtime_applies_place_id_to_registered_template_and_extracts_frontend_fields(self):
        calls = []

        def transport(request: RuntimeRequest):
            calls.append(request)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url, "https://pcmap-api.place.naver.com/graphql")
            self.assertNotIn("Cookie", request.headers)
            self.assertNotIn("Authorization", request.headers)
            body = json.loads(request.body.decode("utf-8"))
            self.assertEqual(body["variables"]["id"], "9876543210")
            self.assertNotIn("$PUBLIC_PLACE_ID", json.dumps(body, ensure_ascii=False))
            return {
                "data": {
                    "place": {
                        "id": "9876543210",
                        "name": "온담쌀국수",
                        "category": "베트남음식",
                        "description": "진한 육수와 신선한 재료로 준비합니다.",
                        "address": "경기도 안양시 동안구 시민대로 1",
                        "menus": [
                            {"name": "얼큰 쌀국수"},
                            {"name": "반미"},
                        ],
                        "keywordReviews": [
                            {"keyword": "음식이 맛있어요", "count": 6657},
                            {"keyword": "재료가 신선해요", "count": 3620},
                        ],
                        "amenities": ["단체석", "포장", "예약", "주차"],
                        "aiBriefing": "베트남음식과 대표 식사 메뉴가 확인됩니다.",
                    }
                }
            }

        registry = {
            "contract_version": "REGISTERED_PLACE_API_RUNTIME_V1",
            "templates": [
                {
                    "template_id": "place-detail-v1",
                    "status": "ACTIVE",
                    "method": "POST",
                    "endpoint": "https://pcmap-api.place.naver.com/graphql",
                    "request_template": {
                        "operationName": "PlaceDetail",
                        "variables": {"id": "$PUBLIC_PLACE_ID"},
                        "query": "query PlaceDetail($id: String!) { place(id: $id) { id name } }",
                    },
                    "field_paths": {
                        "response_place_id": ["data", "place", "id"],
                        "display_name": ["data", "place", "name"],
                        "category": ["data", "place", "category"],
                        "description": ["data", "place", "description"],
                        "address": ["data", "place", "address"],
                        "offerings": ["data", "place", "menus", "*", "name"],
                        "keyword_reviews": {
                            "items": ["data", "place", "keywordReviews", "*"],
                            "keyword": ["keyword"],
                            "count": ["count"],
                        },
                        "amenities": ["data", "place", "amenities", "*"],
                        "ai_briefing": ["data", "place", "aiBriefing"],
                    },
                }
            ],
        }

        client = RegisteredPlaceApiRuntimeClient.from_dict(registry, transport=transport)
        result = client.research("https://map.naver.com/p/entry/place/9876543210")

        self.assertEqual(len(calls), 1)
        self.assertEqual(result["public_place_id"], "9876543210")
        self.assertEqual(result["display_name"], "온담쌀국수")
        self.assertEqual(result["category"], "베트남음식")
        self.assertEqual(result["description"], "진한 육수와 신선한 재료로 준비합니다.")
        self.assertEqual(result["address"], "경기도 안양시 동안구 시민대로 1")
        self.assertEqual(result["offerings"], ["얼큰 쌀국수", "반미"])
        self.assertEqual(
            result["keyword_reviews"],
            [
                {"keyword": "음식이 맛있어요", "count": 6657},
                {"keyword": "재료가 신선해요", "count": 3620},
            ],
        )
        self.assertEqual(result["amenities"], ["단체석", "포장", "예약", "주차"])
        self.assertEqual(result["ai_briefing"], "베트남음식과 대표 식사 메뉴가 확인됩니다.")
        self.assertEqual(result["status"], "NEEDS_CONFIRMATION")
        self.assertEqual({claim["field"] for claim in result["source_claims"]}, {"NAME", "CATEGORY", "DESCRIPTION", "ADDRESS", "OFFERING"})
        self.assertTrue(all(claim["evidence_type"] == "PUBLIC_PAGE" for claim in result["source_claims"]))

    def test_runtime_merges_multiple_active_templates_and_applies_safe_template_headers(self):
        operations = []

        def transport(request: RuntimeRequest):
            body = json.loads(request.body.decode("utf-8"))
            operations.append(body["operationName"])
            self.assertEqual(request.headers["Origin"], "https://pcmap.place.naver.com")
            self.assertEqual(
                request.headers["Referer"],
                "https://pcmap.place.naver.com/restaurant/111222333/home",
            )
            if body["operationName"] == "ReviewStats":
                return {
                    "data": {
                        "visitorReviewStats": {
                            "analysis": {
                                "menus": [{"label": "막창", "count": 627}],
                                "votedKeyword": {
                                    "details": [
                                        {"displayName": "음식이 맛있어요", "count": 1048},
                                    ]
                                },
                            }
                        }
                    }
                }
            return {"data": {"aiBriefing": {"textSummaries": [{"sentence": "리뷰 기반 특징이 확인됩니다."}]}}}

        registry = {
            "contract_version": "REGISTERED_PLACE_API_RUNTIME_V1",
            "templates": [
                {
                    "template_id": "review-stats",
                    "status": "ACTIVE",
                    "method": "POST",
                    "endpoint": "https://pcmap-api.place.naver.com/graphql",
                    "headers": {
                        "Origin": "https://pcmap.place.naver.com",
                        "Referer": "https://pcmap.place.naver.com/restaurant/$PUBLIC_PLACE_ID/home",
                    },
                    "request_template": {
                        "operationName": "ReviewStats",
                        "variables": {"id": "$PUBLIC_PLACE_ID"},
                        "query": "query ReviewStats($id: String!) { visitorReviewStats(id: $id) { id } }",
                    },
                    "field_paths": {
                        "offerings": ["data", "visitorReviewStats", "analysis", "menus", "*", "label"],
                        "keyword_reviews": {
                            "items": ["data", "visitorReviewStats", "analysis", "votedKeyword", "details", "*"],
                            "keyword": ["displayName"],
                            "count": ["count"],
                        },
                    },
                },
                {
                    "template_id": "ai-briefing",
                    "status": "ACTIVE",
                    "method": "POST",
                    "endpoint": "https://pcmap-api.place.naver.com/graphql",
                    "headers": {
                        "Origin": "https://pcmap.place.naver.com",
                        "Referer": "https://pcmap.place.naver.com/restaurant/$PUBLIC_PLACE_ID/home",
                    },
                    "request_template": {
                        "operationName": "AiBriefing",
                        "variables": {"input": {"businessId": "$PUBLIC_PLACE_ID"}},
                        "query": "query AiBriefing($input: AiBriefingInput) { aiBriefing(input: $input) { textSummaries { sentence } } }",
                    },
                    "field_paths": {
                        "ai_briefing": ["data", "aiBriefing", "textSummaries", "*", "sentence"],
                    },
                },
            ],
        }

        client = RegisteredPlaceApiRuntimeClient.from_dict(registry, transport=transport)
        result = client.research("https://map.naver.com/p/entry/place/111222333")

        self.assertEqual(operations, ["ReviewStats", "AiBriefing"])
        self.assertEqual(result["offerings"], ["막창"])
        self.assertEqual(result["keyword_reviews"], [{"keyword": "음식이 맛있어요", "count": 1048}])
        self.assertEqual(result["ai_briefing"], "리뷰 기반 특징이 확인됩니다.")

    def test_runtime_retries_transient_http_errors_before_failing_the_input(self):
        attempts = 0

        def transport(request: RuntimeRequest):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise HTTPError(request.url, 405, "Method Not Allowed", {}, BytesIO(b""))
            return {
                "data": {
                    "place": {
                        "id": "111222333",
                        "name": "재시도식당",
                        "category": "한식",
                    }
                }
            }

        registry = {
            "contract_version": "REGISTERED_PLACE_API_RUNTIME_V1",
            "templates": [
                {
                    "template_id": "retry-template",
                    "status": "ACTIVE",
                    "method": "POST",
                    "endpoint": "https://pcmap-api.place.naver.com/graphql",
                    "request_template": {"variables": {"id": "$PUBLIC_PLACE_ID"}},
                    "field_paths": {
                        "response_place_id": ["data", "place", "id"],
                        "display_name": ["data", "place", "name"],
                        "category": ["data", "place", "category"],
                    },
                }
            ],
        }

        client = RegisteredPlaceApiRuntimeClient.from_dict(registry, transport=transport)
        result = client.research("https://map.naver.com/p/entry/place/111222333")

        self.assertEqual(attempts, 3)
        self.assertEqual(result["display_name"], "재시도식당")

    def test_runtime_returns_partial_fields_when_one_registered_template_fails(self):
        def transport(request: RuntimeRequest):
            body = json.loads(request.body.decode("utf-8"))
            if body["operationName"] == "ReviewStats":
                return {
                    "data": {
                        "visitorReviewStats": {
                            "analysis": {
                                "menus": [{"label": "막창", "count": 627}],
                                "votedKeyword": {"details": [{"displayName": "음식이 맛있어요", "count": 1048}]},
                            }
                        }
                    }
                }
            raise HTTPError(request.url, 405, "Method Not Allowed", {}, BytesIO(b""))

        registry = {
            "contract_version": "REGISTERED_PLACE_API_RUNTIME_V1",
            "templates": [
                {
                    "template_id": "review-stats",
                    "status": "ACTIVE",
                    "method": "POST",
                    "endpoint": "https://pcmap-api.place.naver.com/graphql",
                    "request_template": {"operationName": "ReviewStats", "variables": {"id": "$PUBLIC_PLACE_ID"}},
                    "field_paths": {
                        "offerings": ["data", "visitorReviewStats", "analysis", "menus", "*", "label"],
                        "keyword_reviews": {
                            "items": ["data", "visitorReviewStats", "analysis", "votedKeyword", "details", "*"],
                            "keyword": ["displayName"],
                            "count": ["count"],
                        },
                    },
                },
                {
                    "template_id": "ai-briefing",
                    "status": "ACTIVE",
                    "method": "POST",
                    "endpoint": "https://pcmap-api.place.naver.com/graphql",
                    "request_template": {"operationName": "AiBriefing", "variables": {"id": "$PUBLIC_PLACE_ID"}},
                    "field_paths": {"ai_briefing": ["data", "aiBriefing", "textSummaries", "*", "sentence"]},
                },
            ],
        }

        client = RegisteredPlaceApiRuntimeClient.from_dict(registry, transport=transport)
        result = client.research("https://map.naver.com/p/entry/place/111222333")

        self.assertEqual(result["status"], "INSUFFICIENT_PUBLIC_DATA")
        self.assertEqual(result["offerings"], ["막창"])
        self.assertEqual(result["keyword_reviews"], [{"keyword": "음식이 맛있어요", "count": 1048}])
        self.assertEqual(result["ai_briefing"], "")


if __name__ == "__main__":
    unittest.main()
