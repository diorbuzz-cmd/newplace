from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from naver_place_news import har_observations
from naver_place_news.har_observations import HarAnalysisError, UnsafeOutputLocation, analyze_har


PROJECT_ROOT = Path.cwd().resolve()
SRC = str(PROJECT_ROOT / "src")


def synthetic_har() -> dict[str, object]:
    return {
        "log": {
            "version": "1.2",
            "creator": {"name": "synthetic-test", "version": "1"},
            "entries": [
                {
                    "startedDateTime": "2026-07-20T00:00:00Z",
                    "request": {
                        "method": "POST",
                        "url": "https://new.smartplace.naver.com/api/auth/token?state=FAKE-QUERY-SECRET",
                        "headers": [{"name": "Authorization", "value": "Bearer FAKE-BEARER-SECRET"}],
                        "cookies": [{"name": "session", "value": "FAKE-COOKIE-SECRET"}],
                        "postData": {
                            "mimeType": "application/json",
                            "text": json.dumps({"password": "FAKE-PASSWORD-SECRET"}),
                        },
                    },
                    "response": {
                        "status": 200,
                        "content": {
                            "mimeType": "application/json",
                            "text": json.dumps({"accessToken": "FAKE-ACCESS-TOKEN"}),
                        },
                    },
                },
                {
                    "startedDateTime": "2026-07-20T00:01:00Z",
                    "request": {
                        "method": "POST",
                        "url": "https://new.smartplace.naver.com/api/place/123456789/feed?tracking=FAKE-QUERY-VALUE",
                        "headers": [{"name": "Cookie", "value": "FAKE-COOKIE-SECRET"}],
                        "postData": {
                            "mimeType": "application/json",
                            "text": json.dumps(
                                {
                                    "placeSeq": "987654321",
                                    "feedType": "NEW",
                                    "title": "FAKE-PRIVATE-TITLE",
                                    "description": "FAKE-PRIVATE-DESCRIPTION",
                                    "isScheduled": False,
                                    "isPinned": True,
                                    "media": [],
                                }
                            ),
                        },
                    },
                    "response": {
                        "status": 201,
                        "content": {
                            "mimeType": "application/json",
                            "text": json.dumps(
                                {
                                    "feedSeq": "FEED-777777",
                                    "status": "CREATED",
                                    "privateNote": "FAKE-PRIVATE-RESPONSE",
                                }
                            ),
                        },
                    },
                },
                {
                    "startedDateTime": "2026-07-20T00:02:00Z",
                    "request": {
                        "method": "GET",
                        "url": "https://new.smartplace.naver.com/api/place/123456789/feed/FEED-777777",
                    },
                    "response": {
                        "status": 200,
                        "content": {
                            "mimeType": "application/json",
                            "text": json.dumps({"feedSeq": "FEED-777777", "title": "FAKE-PRIVATE-TITLE"}),
                        },
                    },
                },
                {
                    "startedDateTime": "2026-07-20T00:03:00Z",
                    "request": {
                        "method": "POST",
                        "url": "https://new.smartplace.naver.com/graphql",
                        "postData": {
                            "mimeType": "application/json",
                            "text": json.dumps(
                                [
                                    {
                                        "operationName": "PlaceNews",
                                        "variables": {"placeId": "123456789", "cursor": "FAKE-CURSOR-A"},
                                        "query": "query PlaceNews($placeId: ID!) { place(id: $placeId) { name } }",
                                    },
                                    {
                                        "operationName": "OtherPlaceNews",
                                        "variables": {"placeId": "999999999", "cursor": "FAKE-CURSOR-B"},
                                        "query": "query OtherPlaceNews($placeId: ID!) { place(id: $placeId) { name } }",
                                    },
                                ]
                            ),
                        },
                    },
                    "response": {
                        "status": 200,
                        "content": {
                            "mimeType": "application/json",
                            "text": json.dumps(
                                [
                                    {"data": {"place": {"name": "FAKE-TARGET-STORE"}}},
                                    {"data": {"place": {"name": "FAKE-OTHER-STORE"}}},
                                ]
                            ),
                        },
                    },
                },
            ],
        }
    }


class HarObservationTests(unittest.TestCase):
    def test_sanitizes_values_and_separates_submit_readback_and_graphql_operations(self):
        result = analyze_har(synthetic_har(), source_sha256="a" * 64)

        self.assertEqual(result["analysis_version"], 2)
        self.assertEqual(result["source"]["entry_count"], 4)
        self.assertEqual(result["excluded_sensitive_entry_count"], 1)
        self.assertEqual(len(result["observations"]), 3)

        submit = result["observations"][0]
        self.assertEqual(submit["method"], "POST")
        self.assertEqual(submit["path_template"], "/api/place/{segment}/feed")
        self.assertEqual(submit["query_keys"], ["tracking"])
        self.assertEqual(submit["safety_class"], "MUTATING")
        self.assertEqual(submit["capability"], "CONTENT_SUBMIT")
        self.assertEqual(
            submit["request"]["safe_values"],
            {"feedType": "NEW", "isPinned": True, "isScheduled": False},
        )
        self.assertEqual(submit["entity_scopes"][0]["field"], "placeSeq")
        self.assertRegex(submit["entity_scopes"][0]["label"], r"^scope-\d{4}$")
        self.assertEqual(submit["response"]["status"], 201)

        readback = result["observations"][1]
        self.assertEqual(readback["method"], "GET")
        self.assertEqual(readback["safety_class"], "READ_ONLY")
        self.assertEqual(readback["capability"], "CONTENT_READ_BACK")
        self.assertEqual(readback["path_template"], "/api/place/{segment}/feed/{segment}")
        for ordinary in (submit, readback):
            self.assertNotIn("graphql_operations", ordinary)
            self.assertNotIn("graphql_binding_level", ordinary)

        graphql = result["observations"][2]
        self.assertEqual(graphql["capability"], "GRAPHQL_OPERATION")
        self.assertEqual(len(graphql["graphql_operations"]), 2)
        first, second = graphql["graphql_operations"]
        self.assertEqual(first["request_index"], 0)
        self.assertEqual(first["response_index"], 0)
        self.assertEqual(first["operation_name"], "PlaceNews")
        self.assertEqual(second["request_index"], 1)
        self.assertEqual(second["response_index"], 1)
        self.assertNotEqual(first["entity_scopes"], second["entity_scopes"])
        self.assertEqual(first["response_shape"], {"data": {"place": {"name": "str"}}})

        serialized = json.dumps(result, ensure_ascii=False)
        for forbidden in (
            "FAKE-QUERY-SECRET",
            "FAKE-BEARER-SECRET",
            "FAKE-COOKIE-SECRET",
            "FAKE-PASSWORD-SECRET",
            "FAKE-ACCESS-TOKEN",
            "FAKE-QUERY-VALUE",
            "FAKE-PRIVATE-TITLE",
            "FAKE-PRIVATE-DESCRIPTION",
            "FEED-777777",
            "987654321",
            "123456789",
            "999999999",
            "FAKE-CURSOR-A",
            "FAKE-CURSOR-B",
            "FAKE-TARGET-STORE",
            "FAKE-OTHER-STORE",
            "FAKE-PRIVATE-RESPONSE",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_rejects_invalid_har_shapes(self):
        for invalid in ({}, {"log": {}}, {"log": {"entries": {}}}, {"log": {"entries": [None]}}):
            with self.subTest(invalid=invalid), self.assertRaises(HarAnalysisError):
                analyze_har(invalid, source_sha256="b" * 64)
        invalid_status = synthetic_har()
        invalid_status["log"]["entries"][1]["response"]["status"] = 123456789
        with self.assertRaises(HarAnalysisError):
            analyze_har(invalid_status, source_sha256="b" * 64)

        invalid_sensitive_status = synthetic_har()
        invalid_sensitive_status["log"]["entries"][0]["response"]["status"] = "FAKE-INVALID-STATUS"
        with self.assertRaises(HarAnalysisError):
            analyze_har(invalid_sensitive_status, source_sha256="b" * 64)

        oversized_url = synthetic_har()
        oversized_url["log"]["entries"][1]["request"]["url"] = "https://example.com/" + ("a" * 70_000)
        with self.assertRaises(HarAnalysisError):
            analyze_har(oversized_url, source_sha256="b" * 64)

        query_flood = synthetic_har()
        query_flood["log"]["entries"][1]["request"]["url"] = "https://example.com/api?" + "&".join(
            f"k{index}=v" for index in range(1_100)
        )
        with self.assertRaises(HarAnalysisError):
            analyze_har(query_flood, source_sha256="b" * 64)

    def test_rejects_path_form_and_output_resource_amplification(self):
        path_flood = synthetic_har()
        path_flood["log"]["entries"][1]["request"]["url"] = (
            "https://new.smartplace.naver.com/" + "/".join("x" for _ in range(300))
        )
        with self.assertRaises(HarAnalysisError):
            analyze_har(path_flood, source_sha256="b" * 64)

        form_flood = synthetic_har()
        request = form_flood["log"]["entries"][1]["request"]
        request["postData"] = {
            "mimeType": "application/x-www-form-urlencoded",
            "params": [{"name": f"field{index}", "value": "x"} for index in range(1_100)],
        }
        with self.assertRaises(HarAnalysisError):
            analyze_har(form_flood, source_sha256="b" * 64)

        with tempfile.TemporaryDirectory() as output_dir:
            output_path = Path(output_dir) / "registry.json"
            with mock.patch.object(har_observations, "_MAX_OUTPUT_BYTES", 100):
                with self.assertRaises(UnsafeOutputLocation):
                    har_observations._write_private_registry(output_path, {"blob": "x" * 1_000})
            self.assertFalse(output_path.exists())

    def test_remaining_resource_limits_fail_closed_at_reduced_boundaries(self):
        with mock.patch.object(har_observations, "_MAX_ENTRIES", 0):
            with self.assertRaises(HarAnalysisError):
                analyze_har(synthetic_har(), source_sha256="b" * 64)

        body_value = synthetic_har()
        with mock.patch.object(har_observations, "_MAX_JSON_TEXT_CHARS", 1):
            with self.assertRaises(HarAnalysisError):
                analyze_har(body_value, source_sha256="b" * 64)

        metadata_value = synthetic_har()
        metadata_value["log"]["entries"][1]["request"]["postData"] = {
            "mimeType": "multipart/form-data",
            "params": [{"name": "xx", "value": "x"}],
        }
        with mock.patch.object(har_observations, "_MAX_METADATA_NAME_CHARS", 1):
            with self.assertRaises(HarAnalysisError):
                analyze_har(metadata_value, source_sha256="b" * 64)

        query_value = synthetic_har()
        query_value["log"]["entries"][1]["request"]["url"] = "https://example.com/api?aa=bb"
        with mock.patch.object(har_observations, "_MAX_QUERY_COMPONENT_CHARS", 1):
            with self.assertRaises(HarAnalysisError):
                analyze_har(query_value, source_sha256="b" * 64)

        for limit_name in ("_MAX_SHAPE_DEPTH", "_MAX_SHAPE_KEYS", "_MAX_WALK_DEPTH", "_MAX_WALK_NODES"):
            with self.subTest(limit=limit_name), mock.patch.object(har_observations, limit_name, 0):
                with self.assertRaises(HarAnalysisError):
                    analyze_har(synthetic_har(), source_sha256="b" * 64)

        with tempfile.TemporaryDirectory() as raw_dir:
            raw_path = Path(raw_dir) / "bounded.har"
            raw_path.write_text(json.dumps(synthetic_har()), encoding="utf-8")
            output = PROJECT_ROOT / "var" / "har-observations" / ("bounded-" + uuid.uuid4().hex + ".json")
            with mock.patch.object(har_observations, "_MAX_HAR_BYTES", 1):
                with self.assertRaises(HarAnalysisError):
                    har_observations.sanitize_har_file(raw_path, output)
            self.assertFalse(output.exists())

    def test_untrusted_metadata_keys_paths_and_values_are_not_exposed(self):
        value = {
            "log": {
                "entries": [
                    {
                        "startedDateTime": "2026-07-20T00:04:00ZFAKE-TIME",
                        "request": {
                            "method": "POST",
                            "url": (
                                "https://new.smartplace.naver.com/api/place/1234/feed/"
                                "AlphabetOnlyIdentifier?QUERYVALUEWITHOUTEQUALS"
                            ),
                            "postData": {
                                "mimeType": "application/json; boundary=FAKE-MIME-SECRET",
                                "text": json.dumps(
                                    {
                                        "placeId": "1234",
                                        "feedType": "FAKE-TYPE-SECRET",
                                        "isScheduled": "FAKE-BOOL-SECRET",
                                        "DYNAMICKEYVALUE": {"value": "FAKE-BODY-SECRET"},
                                    }
                                ),
                            },
                        },
                        "response": {
                            "status": 200,
                            "content": {
                                "mimeType": "application/json; boundary=FAKE-RESPONSE-MIME",
                                "text": json.dumps({"DYNAMICRESPONSEKEY": "FAKE-RESPONSE-VALUE"}),
                            },
                        },
                    }
                ]
            }
        }

        result = analyze_har(value, source_sha256="c" * 64)
        self.assertEqual(len(result["observations"]), 1)
        observation = result["observations"][0]
        self.assertEqual(observation["path_template"], "/api/place/{segment}/feed/{segment}")
        self.assertEqual(observation["request"]["mime_type"], "application/json")
        self.assertEqual(observation["response"]["mime_type"], "application/json")
        self.assertEqual(observation["request"]["safe_values"], {})
        serialized = json.dumps(result, ensure_ascii=False)
        for forbidden in (
            "1234",
            "AlphabetOnlyIdentifier",
            "QUERYVALUEWITHOUTEQUALS",
            "FAKE-TIME",
            "FAKE-MIME-SECRET",
            "FAKE-RESPONSE-MIME",
            "FAKE-TYPE-SECRET",
            "FAKE-BOOL-SECRET",
            "DYNAMICKEYVALUE",
            "DYNAMICRESPONSEKEY",
            "FAKE-BODY-SECRET",
            "FAKE-RESPONSE-VALUE",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_metadata_is_canonical_and_omits_timestamps_and_array_cardinality(self):
        value = synthetic_har()
        submit_request = value["log"]["entries"][1]["request"]
        submit_request["url"] = submit_request["url"].replace("tracking=", "TrAcKiNg=")
        submit_request["postData"]["mimeType"] = "application/fake-secret-value"
        submit_body = json.loads(submit_request["postData"]["text"])
        submit_body["TiTlE"] = submit_body.pop("title")
        submit_request["postData"]["text"] = json.dumps(submit_body)
        graphql_body = json.loads(value["log"]["entries"][3]["request"]["postData"]["text"])
        graphql_body[0]["operationName"] = "pLaCeNeWs"
        value["log"]["entries"][3]["request"]["postData"]["text"] = json.dumps(graphql_body)

        result = analyze_har(value, source_sha256="9" * 64)
        submit = result["observations"][0]
        graphql = result["observations"][2]
        self.assertEqual(submit["query_keys"], ["tracking"])
        self.assertEqual(submit["request"]["mime_type"], "")
        self.assertIn("title", submit["request"]["shape"])
        self.assertEqual(graphql["graphql_operations"][0]["operation_name"], "PlaceNews")
        self.assertNotIn("capture_started_at_utc", result["source"])
        self.assertNotIn("capture_ended_at_utc", result["source"])
        self.assertTrue(all("observed_at_utc" not in item for item in result["observations"]))

        serialized = json.dumps(result, ensure_ascii=False)
        for forbidden in (
            "application/fake-secret-value",
            "TrAcKiNg",
            "TiTlE",
            "pLaCeNeWs",
            "2026-07-20T00:",
            '"length"',
        ):
            self.assertNotIn(forbidden, serialized)

    def test_graphql_batch_shape_mismatch_is_fail_closed(self):
        value = synthetic_har()
        value["log"]["entries"][3]["response"]["content"]["text"] = json.dumps(
            {"data": {"place": {"name": "FAKE-WRONG-SHAPE"}}}
        )

        result = analyze_har(value, source_sha256="d" * 64)
        operations = result["observations"][2]["graphql_operations"]
        graphql = result["observations"][2]
        self.assertEqual(len(operations), 2)
        self.assertEqual(graphql["graphql_binding_level"], "UNAVAILABLE")
        self.assertEqual(graphql["request"]["shape"], "PER_OPERATION")
        self.assertEqual(graphql["response"]["shape"], "UNAVAILABLE")
        for operation in operations:
            self.assertIsNone(operation["response_index"])
            self.assertEqual(operation["response_shape"], "UNAVAILABLE")
        self.assertNotIn("FAKE-WRONG-SHAPE", json.dumps(result, ensure_ascii=False))

        malformed_request = {
            "log": {
                "entries": [
                    {
                        "request": {
                            "method": "POST",
                            "url": "https://new.smartplace.naver.com/graphql",
                            "postData": {"mimeType": "application/json", "text": "{}"},
                        },
                        "response": {
                            "status": 200,
                            "content": {"mimeType": "application/json", "text": "{}"},
                        },
                    }
                ]
            }
        }
        malformed = analyze_har(malformed_request, source_sha256="d" * 64)["observations"][0]
        self.assertEqual(malformed["capability"], "UNKNOWN")
        self.assertEqual(malformed["graphql_operations"], [])
        self.assertEqual(malformed["graphql_binding_level"], "UNAVAILABLE")
        self.assertEqual(malformed["request"]["shape"], "UNAVAILABLE")
        self.assertEqual(malformed["response"]["shape"], "UNAVAILABLE")

        scalar_response = synthetic_har()
        scalar_response["log"]["entries"] = [scalar_response["log"]["entries"][3]]
        scalar_response["log"]["entries"][0]["response"]["content"]["text"] = '"scalar"'
        scalar = analyze_har(scalar_response, source_sha256="d" * 64)["observations"][0]
        self.assertEqual(scalar["graphql_binding_level"], "UNAVAILABLE")
        self.assertTrue(all(item["response_index"] is None for item in scalar["graphql_operations"]))
        self.assertTrue(all(item["response_shape"] == "UNAVAILABLE" for item in scalar["graphql_operations"]))

        for invalid_version in (True, 1.0, "1"):
            with self.subTest(persisted_query_version=repr(invalid_version)):
                operation = {
                    "operationName": "PlaceFeed",
                    "query": "query PlaceFeed{place{id}}",
                    "extensions": {
                        "persistedQuery": {
                            "version": invalid_version,
                            "sha256Hash": "a" * 64,
                        }
                    },
                }
                malformed_persisted = {
                    "log": {
                        "entries": [
                            {
                                "request": {
                                    "method": "POST",
                                    "url": "https://new.smartplace.naver.com/graphql",
                                    "postData": {
                                        "mimeType": "application/json",
                                        "text": json.dumps(operation),
                                    },
                                },
                                "response": {
                                    "status": 200,
                                    "content": {"mimeType": "application/json", "text": "{}"},
                                },
                            }
                        ]
                    }
                }
                observation = analyze_har(malformed_persisted, source_sha256="d" * 64)["observations"][0]
                self.assertEqual(observation["graphql_operations"], [])
                self.assertEqual(observation["graphql_binding_level"], "UNAVAILABLE")
                self.assertEqual(observation["request"]["shape"], "UNAVAILABLE")

    def test_array_entity_scopes_do_not_reveal_exact_cardinality(self):
        def analyze(ids):
            value = {
                "log": {
                    "entries": [
                        {
                            "request": {
                                "method": "POST",
                                "url": "https://new.smartplace.naver.com/api/feed",
                                "postData": {
                                    "mimeType": "application/json",
                                    "text": json.dumps({"items": [{"placeId": item} for item in ids]}),
                                },
                            },
                            "response": {
                                "status": 200,
                                "content": {"mimeType": "application/json", "text": "{}"},
                            },
                        }
                    ]
                }
            }
            return analyze_har(value, source_sha256="d" * 64)["observations"][0]

        distinct = analyze(["FAKE-ID-A", "FAKE-ID-B", "FAKE-ID-C"])
        repeated = analyze(["FAKE-ID-A", "FAKE-ID-A", "FAKE-ID-A"])
        distinct_body_scopes = [item for item in distinct["entity_scopes"] if item["source"] == "body"]
        repeated_body_scopes = [item for item in repeated["entity_scopes"] if item["source"] == "body"]
        self.assertEqual(len(distinct_body_scopes), 1)
        self.assertEqual(len(repeated_body_scopes), 1)
        self.assertEqual(distinct_body_scopes, repeated_body_scopes)
        serialized = json.dumps([distinct, repeated], ensure_ascii=False)
        self.assertNotIn("FAKE-ID", serialized)

        def analyze_query(values):
            query = "&".join(f"placeId={value}" for value in values)
            value = {
                "log": {
                    "entries": [
                        {
                            "request": {
                                "method": "GET",
                                "url": "https://new.smartplace.naver.com/api/feed?" + query,
                            },
                            "response": {"status": 200, "content": {}},
                        }
                    ]
                }
            }
            observation = analyze_har(value, source_sha256="d" * 64)["observations"][0]
            return [item for item in observation["entity_scopes"] if item["source"] == "query"]

        self.assertEqual(analyze_query(["FAKE-ID-A"]), analyze_query(["FAKE-ID-A", "FAKE-ID-B"]))

        path_value = {
            "log": {
                "entries": [
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/api/place/FAKE-ID-A/feed",
                        },
                        "response": {"status": 200, "content": {}},
                    },
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/api/place/FAKE-ID-B/feed",
                        },
                        "response": {"status": 200, "content": {}},
                    },
                ]
            }
        }
        path_observations = analyze_har(path_value, source_sha256="d" * 64)["observations"]
        path_labels = [
            next(item["label"] for item in observation["entity_scopes"] if item["source"] == "path")
            for observation in path_observations
        ]
        self.assertEqual(path_labels[0], path_labels[1])

    def test_path_query_and_body_scopes_use_capture_local_opaque_labels(self):
        value = {
            "log": {
                "entries": [
                    {
                        "request": {
                            "method": "GET",
                            "url": (
                                "https://new.smartplace.naver.com/api/place/1234/feed/AlphabetOnlyIdentifier"
                                "?placeId=1234&storeId=AlphabetOnlyIdentifier"
                            ),
                        },
                        "response": {"status": 200, "content": {"mimeType": "application/json", "text": "{}"}},
                    }
                ]
            }
        }

        result = analyze_har(value, source_sha256="e" * 64)
        observation = result["observations"][0]
        self.assertEqual(observation["path_template"], "/api/place/{segment}/feed/{segment}")
        labels = [scope["label"] for scope in observation["entity_scopes"]]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertTrue(labels)
        self.assertTrue(all(label.startswith("scope-") for label in labels))
        self.assertRegex(observation["endpoint_label"], r"^endpoint-\d{4}$")
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("1234", serialized)
        self.assertNotIn("AlphabetOnlyIdentifier", serialized)

        route_named_id = {
            "log": {
                "entries": [
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/api/place/news/feed",
                        },
                        "response": {"status": 200, "content": {}},
                    }
                ]
            }
        }
        route_named = analyze_har(route_named_id, source_sha256="e" * 64)["observations"][0]
        self.assertEqual(route_named["path_template"], "/api/place/{segment}/feed")
        self.assertEqual(len([item for item in route_named["entity_scopes"] if item["source"] == "path"]), 1)

    def test_capability_interpretation_is_not_reported_as_direct_observation(self):
        result = analyze_har(synthetic_har(), source_sha256="f" * 64)
        for observation in result["observations"]:
            expected = "UNAVAILABLE" if observation["capability"] == "UNKNOWN" else "INFERRED"
            self.assertEqual(observation["capability_evidence_level"], expected)

    def test_body_graphql_safety_and_empty_coverage_evidence_are_explicit(self):
        value = {
            "log": {
                "entries": [
                    {
                        "request": {"method": "POST", "url": "https://new.smartplace.naver.com/graphql"},
                        "response": {"status": 200, "content": {}},
                    },
                    {
                        "request": {
                            "method": "POST",
                            "url": "https://new.smartplace.naver.com/api/feed",
                            "postData": {"mimeType": "application/json", "text": "{}"},
                        },
                        "response": {
                            "status": 200,
                            "content": {"mimeType": "application/json", "text": "{}"},
                        },
                    },
                ]
            }
        }

        result = analyze_har(value, source_sha256="0" * 64)
        bodyless_graphql, observed_empty = result["observations"]
        self.assertEqual(bodyless_graphql["capability"], "UNKNOWN")
        self.assertEqual(bodyless_graphql["capability_evidence_level"], "UNAVAILABLE")
        self.assertEqual(bodyless_graphql["graphql_binding_level"], "UNAVAILABLE")
        self.assertEqual(bodyless_graphql["graphql_operations"], [])
        self.assertEqual(bodyless_graphql["request"]["body_evidence_level"], "UNAVAILABLE")
        self.assertEqual(bodyless_graphql["request"]["shape"], "UNAVAILABLE")
        self.assertEqual(bodyless_graphql["response"]["body_evidence_level"], "UNAVAILABLE")
        self.assertEqual(bodyless_graphql["response"]["shape"], "UNAVAILABLE")

        self.assertEqual(observed_empty["request"]["body_evidence_level"], "OBSERVED")
        self.assertEqual(observed_empty["request"]["shape"], {})
        self.assertEqual(observed_empty["response"]["body_evidence_level"], "OBSERVED")
        self.assertEqual(observed_empty["response"]["shape"], {})
        self.assertEqual(observed_empty["safety_class"], "AMBIGUOUS")
        self.assertEqual(observed_empty["safety_evidence_level"], "UNAVAILABLE")

        non_finite_value = {
            "log": {
                "entries": [
                    {
                        "request": {"method": "GET", "url": "https://new.smartplace.naver.com/api/feed"},
                        "response": {
                            "status": 200,
                            "content": {"mimeType": "application/json", "text": "NaN"},
                        },
                    }
                ]
            }
        }
        non_finite = analyze_har(non_finite_value, source_sha256="0" * 64)["observations"][0]
        self.assertEqual(non_finite["response"]["body_evidence_level"], "UNAVAILABLE")
        self.assertEqual(non_finite["response"]["shape"], "UNAVAILABLE")
        non_finite_value["log"]["entries"][0]["response"]["content"]["text"] = "1e9999"
        overflow = analyze_har(non_finite_value, source_sha256="0" * 64)["observations"][0]
        self.assertEqual(overflow["response"]["body_evidence_level"], "UNAVAILABLE")
        self.assertEqual(overflow["response"]["shape"], "UNAVAILABLE")

        observed_null = synthetic_har()
        observed_null["log"]["entries"] = [observed_null["log"]["entries"][2]]
        observed_null["log"]["entries"][0]["response"]["content"]["text"] = "null"
        null_response = analyze_har(observed_null, source_sha256="0" * 64)["observations"][0]["response"]
        self.assertEqual(null_response["body_evidence_level"], "OBSERVED")
        self.assertEqual(null_response["shape"], "null")

        empty = analyze_har({"log": {"entries": []}}, source_sha256="0" * 64)
        self.assertEqual(empty["coverage"]["capability_interpretation_level"], "UNAVAILABLE")

    def test_rejects_url_userinfo(self):
        value = {
            "log": {
                "entries": [
                    {
                        "request": {"method": "GET", "url": "https://FAKE-USER@example.com/api/feed"},
                        "response": {"status": 200, "content": {}},
                    }
                ]
            }
        }
        with self.assertRaises(HarAnalysisError):
            analyze_har(value, source_sha256="1" * 64)

    def test_unknown_host_is_opaque_and_unexpected_method_is_rejected(self):
        value = {
            "log": {
                "entries": [
                    {
                        "request": {"method": "GET", "url": "https://CustomerName.naver.com/api/feed"},
                        "response": {"status": 200, "content": {}},
                    }
                ]
            }
        }
        result = analyze_har(value, source_sha256="2" * 64)
        self.assertRegex(result["observations"][0]["host"], r"^host-\d{4}$")
        self.assertNotIn("CustomerName", json.dumps(result, ensure_ascii=False))

        value["log"]["entries"][0]["request"]["method"] = "GET-FAKE-SECRET"
        with self.assertRaises(HarAnalysisError):
            analyze_har(value, source_sha256="3" * 64)

    def test_encoded_auth_path_and_authorization_alias_exclude_entries(self):
        value = {
            "log": {
                "entries": [
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/api/%61uth/profile",
                        },
                        "response": {"status": 200, "content": {}},
                    },
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/api/place/1234/feed",
                        },
                        "response": {
                            "status": 200,
                            "content": {
                                "mimeType": "application/json",
                                "text": json.dumps({"authorizationData": "FAKE-AUTH-VALUE"}),
                            },
                        },
                    },
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/api/feed?session=FAKE-SESSION-VALUE",
                        },
                        "response": {"status": 200, "content": {}},
                    },
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/api/%6fauth2/callback",
                        },
                        "response": {"status": 200, "content": {}},
                    },
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/api/sessions/current",
                        },
                        "response": {"status": 200, "content": {}},
                    },
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/api/authentication/check",
                        },
                        "response": {"status": 200, "content": {}},
                    },
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/oauth2callback",
                        },
                        "response": {"status": 200, "content": {}},
                    },
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://new.smartplace.naver.com/sessions-v2",
                        },
                        "response": {"status": 200, "content": {}},
                    },
                ]
            }
        }

        result = analyze_har(value, source_sha256="4" * 64)
        self.assertEqual(result["excluded_sensitive_entry_count"], 8)
        self.assertEqual(result["observations"], [])
        self.assertNotIn("FAKE-AUTH-VALUE", json.dumps(result, ensure_ascii=False))
        self.assertNotIn("FAKE-SESSION-VALUE", json.dumps(result, ensure_ascii=False))

    def test_form_oauth_graphql_and_multi_encoded_auth_entries_are_excluded(self):
        entries = [
            {
                "request": {
                    "method": "POST",
                    "url": "https://new.smartplace.naver.com/api/profile",
                    "postData": {
                        "mimeType": "multipart/form-data",
                        "params": [{"name": "password", "value": "FAKE-FORM-SECRET"}],
                    },
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "POST",
                    "url": "https://new.smartplace.naver.com/api/callback",
                    "postData": {
                        "mimeType": "application/x-www-form-urlencoded",
                        "text": "state=FAKE-OAUTH-STATE",
                    },
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "GET",
                    "url": "https://new.smartplace.naver.com/api/profile?code=FAKE-OAUTH-CODE",
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "GET",
                    "url": "https://new.smartplace.naver.com/api/%256fauth2callback",
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "GET",
                    "url": "https://new.smartplace.naver.com/api/authorize/callback",
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "GET",
                    "url": "https://new.smartplace.naver.com/api/auth-token/check",
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "GET",
                    "url": "https://new.smartplace.naver.com/api/authenticate/check",
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "GET",
                    "url": "https://new.smartplace.naver.com/api/user-login/profile",
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "GET",
                    "url": "https://new.smartplace.naver.com/api%5cauth%5ctoken",
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "POST",
                    "url": "https://new.smartplace.naver.com/api/profile",
                    "postData": {
                        "mimeType": "multipart/form-data",
                        "params": [{"name": "%70assword", "value": "FAKE-ENCODED-FORM-SECRET"}],
                    },
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "POST",
                    "url": "https://new.smartplace.naver.com/api/profile",
                    "postData": {
                        "mimeType": "multipart/form-data; boundary=fake",
                        "text": "--fake\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\nFAKE-RAW-MULTIPART-SECRET",
                        "params": [],
                    },
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "POST",
                    "url": "https://new.smartplace.naver.com/graphql",
                    "postData": {
                        "mimeType": "application/json",
                        "text": json.dumps(
                            {
                                "operationName": "AuthorizationCode",
                                "query": "mutation AuthorizationCode{authorizationCode}",
                            }
                        ),
                    },
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "POST",
                    "url": "https://new.smartplace.naver.com/graphql",
                    "postData": {
                        "mimeType": "application/json",
                        "text": json.dumps({"query": "mutation { authorize(code: \"FAKE-CODE\") }"}),
                    },
                },
                "response": {"status": 200, "content": {}},
            },
            {
                "request": {
                    "method": "POST",
                    "url": "https://new.smartplace.naver.com/graphql",
                    "postData": {
                        "mimeType": "application/json",
                        "text": json.dumps(
                            {
                                "operationName": "Login",
                                "query": "mutation Login($password:String!){login(password:$password){token}}",
                                "variables": {"value": "FAKE-GRAPHQL-SECRET"},
                            }
                        ),
                    },
                },
                "response": {"status": 200, "content": {}},
            },
        ]
        result = analyze_har({"log": {"entries": entries}}, source_sha256="9" * 64)
        self.assertEqual(result["excluded_sensitive_entry_count"], 14)
        self.assertEqual(result["observations"], [])
        serialized = json.dumps(result, ensure_ascii=False)
        for forbidden in (
            "FAKE-FORM-SECRET",
            "FAKE-OAUTH-STATE",
            "FAKE-OAUTH-CODE",
            "FAKE-GRAPHQL-SECRET",
            "FAKE-RAW-MULTIPART-SECRET",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_excluded_entries_do_not_shift_labels_and_array_shape_hides_emptiness(self):
        retained = {
            "request": {"method": "GET", "url": "https://new.smartplace.naver.com/api/feed"},
            "response": {
                "status": 200,
                "content": {"mimeType": "application/json", "text": json.dumps({"retainedUnknown": []})},
            },
        }
        excluded = {
            "request": {"method": "GET", "url": "https://new.smartplace.naver.com/api/login"},
            "response": {
                "status": 200,
                "content": {"mimeType": "application/json", "text": json.dumps({"excludedUnknown": [1]})},
            },
        }
        baseline = analyze_har({"log": {"entries": [retained]}}, source_sha256="a" * 64)
        preceded = analyze_har({"log": {"entries": [excluded, retained]}}, source_sha256="a" * 64)
        self.assertEqual(baseline["observations"][0]["response"], preceded["observations"][0]["response"])

        non_empty = json.loads(json.dumps(retained))
        non_empty["response"]["content"]["text"] = json.dumps({"retainedUnknown": [1]})
        non_empty_result = analyze_har({"log": {"entries": [non_empty]}}, source_sha256="a" * 64)
        self.assertEqual(
            baseline["observations"][0]["response"]["shape"],
            non_empty_result["observations"][0]["response"]["shape"],
        )

    def test_direct_sanitize_rejects_arbitrary_output_location(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            raw_path = Path(raw_dir) / "synthetic.har"
            raw_path.write_text(json.dumps(synthetic_har()), encoding="utf-8")
            arbitrary_output = Path(raw_dir) / "outside.json"
            with self.assertRaises(UnsafeOutputLocation):
                har_observations.sanitize_har_file(raw_path, arbitrary_output)
            self.assertFalse(arbitrary_output.exists())
            nested_output = PROJECT_ROOT / "var" / "har-observations" / "nested" / "outside.json"
            with self.assertRaises(UnsafeOutputLocation):
                har_observations.sanitize_har_file(raw_path, nested_output)
            self.assertFalse(nested_output.exists())

    @unittest.skipUnless(os.name == "nt", "Windows namespace rule")
    def test_direct_sanitize_rejects_unc_input_namespace_before_open(self):
        output = PROJECT_ROOT / "var" / "har-observations" / ("unc-" + uuid.uuid4().hex + ".json")
        with self.assertRaises(har_observations.UnsafeInputLocation):
            har_observations.sanitize_har_file(
                Path(r"\\localhost\C$\synthetic.har"),
                output,
            )
        self.assertFalse(output.exists())

    def test_har_docs_match_registry_v2_and_separate_evidence_from_mapping_status(self):
        runbook = (PROJECT_ROOT / "docs" / "runbooks" / "har-evidence-analysis.md").read_text(encoding="utf-8")
        collector = (PROJECT_ROOT / "agents" / "evidence-collector.md").read_text(encoding="utf-8")

        self.assertIn('"analysis_version": 2', runbook)
        self.assertIn('"endpoint_label": "endpoint-0001"', runbook)
        self.assertNotIn("endpoint_fingerprint", runbook)
        self.assertNotIn("scope fingerprint", runbook)
        self.assertIn('"evidence_level": "OBSERVED"', collector)
        self.assertIn('"mapping_status": "UNVERIFIED"', collector)
        self.assertIn('"source_type": "CAPTURE"', collector)
        self.assertIn('"publish_status": "BLOCKED_UNVERIFIED_MAPPING"', collector)
        self.assertNotIn('"publish_status": "READY"', collector)
        self.assertIn('`analysis_version == 2`', collector)
        for required_field in ("body_evidence_level", "safety_evidence_level", "graphql_binding_level"):
            self.assertIn(required_field, runbook)
            self.assertIn(required_field, collector)
        self.assertNotIn('"status": "OBSERVED"', collector)
        self.assertNotIn("`OBSERVED`, `OFFICIAL`, `UNVERIFIED`", collector)

    def test_cli_reads_external_har_and_writes_only_private_sanitized_registry(self):
        output_relative = f"var/har-observations/test-{uuid.uuid4().hex}.json"
        output_path = PROJECT_ROOT / output_relative
        with tempfile.TemporaryDirectory() as raw_dir:
            raw_path = Path(raw_dir) / "synthetic.har"
            raw_bytes = json.dumps(synthetic_har()).encode("utf-8")
            raw_path.write_bytes(raw_bytes)
            env = os.environ.copy()
            env["PYTHONPATH"] = SRC
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "naver_place_news.har_observations",
                    "--input",
                    str(raw_path),
                    "--output",
                    output_relative,
                ],
                cwd=PROJECT_ROOT,
                env=env,
                text=True,
                encoding="utf-8",
                capture_output=True,
            )
        try:
            self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
            self.assertEqual(completed.stderr, "")
            summary = json.loads(completed.stdout)
            self.assertEqual(summary["ok"], True)
            self.assertEqual(summary["observations"], 3)
            self.assertEqual(summary["excluded_sensitive_entries"], 1)
            self.assertEqual(summary["output"], output_relative)
            registry = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(registry["source"]["sha256"], hashlib.sha256(raw_bytes).hexdigest())
            serialized = completed.stdout + output_path.read_text(encoding="utf-8")
            self.assertNotIn("FAKE-BEARER-SECRET", serialized)
            self.assertNotIn("FAKE-PRIVATE-TITLE", serialized)
        finally:
            if output_path.exists():
                output_path.unlink()

    def test_cli_preserves_large_existing_registry_and_reports_output_error(self):
        output_relative = f"var/har-observations/existing-{uuid.uuid4().hex}.json"
        output_path = PROJECT_ROOT / output_relative
        original = "KEEP-EXISTING\n" * 10_000
        output_path.write_text(original, encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONPATH"] = SRC
        try:
            with tempfile.TemporaryDirectory() as raw_dir:
                raw_path = Path(raw_dir) / "synthetic.har"
                raw_path.write_text(json.dumps(synthetic_har()), encoding="utf-8")
                completed = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "naver_place_news.har_observations",
                        "--input",
                        str(raw_path),
                        "--output",
                        output_relative,
                    ],
                    cwd=PROJECT_ROOT,
                    env=env,
                    text=True,
                    encoding="utf-8",
                    capture_output=True,
                )

            self.assertEqual(completed.returncode, 2)
            self.assertEqual(completed.stderr, "")
            self.assertEqual(json.loads(completed.stdout)["error"], "UNSAFE_OUTPUT")
            self.assertEqual(output_path.read_text(encoding="utf-8"), original)
        finally:
            output_path.unlink(missing_ok=True)

    def test_cli_rejects_raw_har_inside_project_and_does_not_echo_path(self):
        raw_path = PROJECT_ROOT / f"synthetic-{uuid.uuid4().hex}.har"
        raw_path.write_text(json.dumps(synthetic_har()), encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONPATH"] = SRC
        try:
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "naver_place_news.har_observations",
                    "--input",
                    str(raw_path),
                    "--output",
                    f"var/har-observations/rejected-{uuid.uuid4().hex}.json",
                ],
                cwd=PROJECT_ROOT,
                env=env,
                text=True,
                encoding="utf-8",
                capture_output=True,
            )
            self.assertEqual(completed.returncode, 2)
            self.assertEqual(completed.stderr, "")
            error = json.loads(completed.stdout)
            self.assertEqual(error["error"], "UNSAFE_INPUT_LOCATION")
            self.assertNotIn(raw_path.name, completed.stdout)
        finally:
            raw_path.unlink(missing_ok=True)

    def test_cli_argument_error_is_generic_and_does_not_echo_input(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = SRC
        completed = subprocess.run(
            [sys.executable, "-m", "naver_place_news.har_observations", "--FAKE-SECRET-PATH"],
            cwd=PROJECT_ROOT,
            env=env,
            text=True,
            encoding="utf-8",
            capture_output=True,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(completed.stderr, "")
        self.assertNotIn("FAKE-SECRET-PATH", completed.stdout)
        self.assertEqual(json.loads(completed.stdout)["error"], "ARGUMENT_ERROR")

    def test_cli_rejects_nested_private_output(self):
        output_relative = f"var/har-observations/nested-{uuid.uuid4().hex}/rejected.json"
        output_path = PROJECT_ROOT / output_relative
        with tempfile.TemporaryDirectory() as raw_dir:
            raw_path = Path(raw_dir) / "synthetic.har"
            raw_path.write_text(json.dumps(synthetic_har()), encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONPATH"] = SRC
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "naver_place_news.har_observations",
                    "--input",
                    str(raw_path),
                    "--output",
                    output_relative,
                ],
                cwd=PROJECT_ROOT,
                env=env,
                text=True,
                encoding="utf-8",
                capture_output=True,
            )
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(json.loads(completed.stdout)["error"], "UNSAFE_OUTPUT")
        self.assertFalse(output_path.exists())

    def test_cli_rejects_counterfeit_project_root(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = SRC
        with tempfile.TemporaryDirectory() as fake_project_dir, tempfile.TemporaryDirectory() as raw_dir:
            fake_project = Path(fake_project_dir)
            (fake_project / "AGENTS.md").write_text("synthetic marker", encoding="utf-8")
            (fake_project / "pyproject.toml").write_text("[project]\nname='synthetic'\n", encoding="utf-8")
            raw_path = Path(raw_dir) / "synthetic.har"
            raw_path.write_text(json.dumps(synthetic_har()), encoding="utf-8")
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "naver_place_news.har_observations",
                    "--input",
                    str(raw_path),
                    "--output",
                    "var/har-observations/counterfeit.json",
                ],
                cwd=fake_project,
                env=env,
                text=True,
                encoding="utf-8",
                capture_output=True,
            )

            self.assertEqual(completed.returncode, 2)
            self.assertEqual(completed.stderr, "")
            self.assertEqual(json.loads(completed.stdout)["error"], "UNSAFE_OUTPUT")
            self.assertFalse((fake_project / "var" / "har-observations" / "counterfeit.json").exists())

    def test_cli_rejects_symlink_har_input_when_supported(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            target = Path(raw_dir) / "target.har"
            alias = Path(raw_dir) / "alias.har"
            target.write_text(json.dumps(synthetic_har()), encoding="utf-8")
            try:
                alias.symlink_to(target)
            except OSError as exc:
                self.skipTest(f"symlink unavailable: {type(exc).__name__}")
            env = os.environ.copy()
            env["PYTHONPATH"] = SRC
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "naver_place_news.har_observations",
                    "--input",
                    str(alias),
                    "--output",
                    f"var/har-observations/rejected-{uuid.uuid4().hex}.json",
                ],
                cwd=PROJECT_ROOT,
                env=env,
                text=True,
                encoding="utf-8",
                capture_output=True,
            )
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(json.loads(completed.stdout)["error"], "UNSAFE_INPUT_LOCATION")

    def test_cli_rejects_hardlinked_har_input_when_supported(self):
        internal = PROJECT_ROOT / f"synthetic-{uuid.uuid4().hex}.har"
        output_relative = f"var/har-observations/rejected-{uuid.uuid4().hex}.json"
        output_path = PROJECT_ROOT / output_relative
        internal.write_text(json.dumps(synthetic_har()), encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONPATH"] = SRC
        try:
            with tempfile.TemporaryDirectory() as raw_dir:
                alias = Path(raw_dir) / "alias.har"
                try:
                    os.link(internal, alias)
                except OSError as exc:
                    self.skipTest(f"hardlink unavailable: {type(exc).__name__}")
                completed = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "naver_place_news.har_observations",
                        "--input",
                        str(alias),
                        "--output",
                        output_relative,
                    ],
                    cwd=PROJECT_ROOT,
                    env=env,
                    text=True,
                    encoding="utf-8",
                    capture_output=True,
                )
            self.assertEqual(completed.returncode, 2)
            self.assertEqual(json.loads(completed.stdout)["error"], "UNSAFE_INPUT_LOCATION")
            self.assertFalse(output_path.exists())
        finally:
            internal.unlink(missing_ok=True)
            output_path.unlink(missing_ok=True)

    def test_read_rejects_parent_identity_change_during_open(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            raw_path = Path(raw_dir) / "synthetic.har"
            raw_path.write_text(json.dumps(synthetic_har()), encoding="utf-8")
            stable = har_observations._component_identities(raw_path.parent, HarAnalysisError)
            changed = stable + (("swapped", 0, 0, 0),)
            with mock.patch.object(har_observations, "_component_identities", side_effect=[stable, changed]):
                with self.assertRaises(HarAnalysisError):
                    har_observations._read_regular_no_follow(
                        raw_path,
                        max_bytes=har_observations._MAX_HAR_BYTES,
                        error_type=HarAnalysisError,
                    )

    def test_write_rejects_parent_identity_change_before_publish(self):
        with tempfile.TemporaryDirectory() as output_dir:
            output_path = Path(output_dir) / "registry.json"
            stable = har_observations._component_identities(output_path.parent, UnsafeOutputLocation)
            changed = stable + (("swapped", 0, 0, 0),)
            with mock.patch.object(
                har_observations,
                "_component_identities",
                side_effect=[stable, changed, stable],
            ):
                with self.assertRaises(UnsafeOutputLocation):
                    har_observations._write_private_registry(output_path, {"ok": True})
            self.assertFalse(output_path.exists())


if __name__ == "__main__":
    unittest.main()
