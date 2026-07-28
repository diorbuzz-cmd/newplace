from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

from naver_place_news import har_observations
from naver_place_news.public_place_api_template import (
    PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1,
    PublicPlaceApiTemplateError,
    extract_public_place_api_templates,
)
import naver_place_news.public_place_api_template as template_module


TARGET_ID = "2058545204"
OTHER_ID = "9999999999"
SECRET_SENTINEL = "RAW-AUTH-SECRET-SENTINEL"
REVIEW_SENTINEL = "PRIVATE-REVIEW-TEXT-SENTINEL"


def har_document(*entries: object) -> dict[str, object]:
    return {"log": {"entries": list(entries)}}


def graphql_entry(
    request_body: object | None = None,
    response_body: object | None = None,
    *,
    request_text: str | None = None,
    response_text: str | None = None,
    url: str = "https://pcmap-api.place.naver.com/graphql",
) -> dict[str, object]:
    if request_body is None:
        request_body = {
            "operationName": "GetPlace",
            "variables": {"placeId": TARGET_ID},
            "query": "query GetPlace($placeId: ID!) { business(id: $placeId) { id name } }",
        }
    if response_body is None:
        response_body = {"data": {"business": {"id": TARGET_ID, "name": "Synthetic Store"}}}
    return {
        "request": {
            "method": "POST",
            "url": url,
            "headers": [
                {"name": "Authorization", "value": SECRET_SENTINEL},
                {"name": "Cookie", "value": SECRET_SENTINEL},
            ],
            "postData": {
                "mimeType": "application/json",
                "text": json.dumps(request_body) if request_text is None else request_text,
            },
        },
        "response": {
            "status": 200,
            "headers": [{"name": "Set-Cookie", "value": SECRET_SENTINEL}],
            "content": {
                "mimeType": "application/json",
                "text": json.dumps(response_body) if response_text is None else response_text,
            },
        },
    }


def rest_entry(
    route: str = "summary",
    *,
    place_id: str = TARGET_ID,
    response_body: object | None = None,
) -> dict[str, object]:
    if response_body is None:
        response_body = {"id": TARGET_ID, "name": "Synthetic Store"}
    return {
        "request": {
            "method": "GET",
            "url": f"https://map.naver.com/p/api/place/{route}/{place_id}",
            "headers": [{"name": "Cookie", "value": SECRET_SENTINEL}],
        },
        "response": {
            "status": 200,
            "content": {"mimeType": "application/json", "text": json.dumps(response_body)},
        },
    }


class PublicPlaceApiTemplateTests(unittest.TestCase):
    def assert_private_values_absent(self, value: object) -> str:
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True)
        for forbidden in (TARGET_ID, OTHER_ID, SECRET_SENTINEL, REVIEW_SENTINEL, "Synthetic Store"):
            self.assertNotIn(forbidden, serialized)
        return serialized

    def test_malformed_unrelated_url_is_skipped_before_body_and_valid_graphql_survives(self):
        malformed = {
            "request": {
                "method": "POST",
                "url": "https://[malformed-url",
                "postData": {"text": SECRET_SENTINEL},
            },
            "response": {"content": {"text": REVIEW_SENTINEL}},
        }

        result = extract_public_place_api_templates(har_document(malformed, graphql_entry()), TARGET_ID)

        self.assertEqual(result["contract_version"], PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1)
        self.assertEqual(result["excluded_counts"]["MALFORMED_URL"], 1)
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["status"], "VERIFIED")
        self.assert_private_values_absent(result)

    def test_graphql_variables_place_id_and_exact_query_literal_are_substituted(self):
        variable_candidate = graphql_entry()
        literal_candidate = graphql_entry(
            {
                "operationName": "GetLiteralPlace",
                "variables": {},
                "query": f'query GetLiteralPlace {{ business(id: "{TARGET_ID}") {{ id name }} }}',
            }
        )

        candidates = extract_public_place_api_templates(
            har_document(variable_candidate, literal_candidate), TARGET_ID
        )["candidates"]

        self.assertEqual(len(candidates), 2)
        variable, literal = candidates
        self.assertEqual(variable["request_template"]["variables"]["placeId"], "$PUBLIC_PLACE_ID")
        self.assertIn("$.variables.placeId", variable["place_id_binding_paths"])
        self.assertIn('id: "$PUBLIC_PLACE_ID"', literal["request_template"]["query"])
        self.assertIn("$.query", literal["place_id_binding_paths"])
        self.assert_private_values_absent(candidates)

    def test_graphql_unquoted_int_place_id_is_substituted_and_wrong_scope_is_rejected(self):
        unquoted = graphql_entry(
            {
                "operationName": "GetUnquotedPlace",
                "variables": {},
                "query": f"query GetUnquotedPlace {{ business(id: {TARGET_ID}) {{ id name }} }}",
            }
        )
        wrong = graphql_entry(
            {
                "operationName": "GetWrongUnquotedPlace",
                "variables": {},
                "query": f"query GetWrongUnquotedPlace {{ business(id: {OTHER_ID}) {{ id name }} }}",
            }
        )

        result = extract_public_place_api_templates(har_document(unquoted, wrong), TARGET_ID)

        self.assertEqual(len(result["candidates"]), 1)
        candidate = result["candidates"][0]
        self.assertIn("id: $PUBLIC_PLACE_ID", candidate["request_template"]["query"])
        self.assertNotIn('"$PUBLIC_PLACE_ID"', candidate["request_template"]["query"])
        self.assertIn("$.query", candidate["place_id_binding_paths"])
        self.assertEqual(result["excluded_counts"]["WRONG_PLACE_SCOPE"], 1)
        self.assert_private_values_absent(result)

    def test_no_actual_target_binding_is_excluded_without_leaking_values(self):
        no_binding = graphql_entry(
            {
                "operationName": "ListPlaces",
                "variables": {"limit": 25, "year": 2026},
                "query": "query ListPlaces($limit: Int!) { businesses(limit: $limit) { id name } }",
            }
        )

        result = extract_public_place_api_templates(har_document(no_binding), TARGET_ID)

        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["excluded_counts"]["NO_TARGET_BINDING"], 1)
        self.assert_private_values_absent(result)

    def test_unknown_integer_id_like_variable_argument_and_default_are_fail_closed(self):
        unknown_variable = graphql_entry(
            {
                "operationName": "GetMerchantPlace",
                "variables": {"placeId": TARGET_ID, "merchantId": int(OTHER_ID)},
                "query": "query GetMerchantPlace($placeId: ID!) { business(id: $placeId) { id } }",
            }
        )
        unknown_string_variable = graphql_entry(
            {
                "operationName": "GetStringMerchantPlace",
                "variables": {"placeId": TARGET_ID, "merchantId": OTHER_ID},
                "query": "query GetStringMerchantPlace($placeId: ID!) { business(id: $placeId) { id } }",
            }
        )
        unknown_argument = graphql_entry(
            {
                "operationName": "GetSellerPlace",
                "variables": {"placeId": TARGET_ID},
                "query": (
                    "query GetSellerPlace($placeId: ID!) { "
                    f"business(id: $placeId, sellerId: {OTHER_ID}) {{ id }} }}"
                ),
            }
        )
        unknown_default = graphql_entry(
            {
                "operationName": "GetDefaultSellerPlace",
                "variables": {"placeId": TARGET_ID},
                "query": (
                    "query GetDefaultSellerPlace("
                    f"$placeId: ID!, $sellerId: ID = {OTHER_ID}) "
                    "{ business(id: $placeId) { id } }"
                ),
            }
        )
        unknown_variable_reference = graphql_entry(
            {
                "operationName": "GetReferencedSellerPlace",
                "variables": {"placeId": TARGET_ID, "seller": int(OTHER_ID)},
                "query": (
                    "query GetReferencedSellerPlace($placeId: ID!, $seller: ID!) { "
                    "business(id: $placeId, sellerId: $seller) { id } }"
                ),
            }
        )
        wrong_approved_variable_reference = graphql_entry(
            {
                "operationName": "GetAliasedIdPlace",
                "variables": {"placeId": TARGET_ID, "seller": int(OTHER_ID)},
                "query": (
                    "query GetAliasedIdPlace($placeId: ID!, $seller: ID!) { "
                    "business(id: $placeId) { id } seller(id: $seller) { id } }"
                ),
            }
        )
        unknown_compound_argument = graphql_entry(
            {
                "operationName": "GetCompoundSellerPlace",
                "variables": {"placeId": TARGET_ID},
                "query": (
                    "query GetCompoundSellerPlace($placeId: ID!) { "
                    f"business(id: $placeId, sellerId: [{OTHER_ID}]) {{ id }} }}"
                ),
            }
        )
        ordinary_integers = graphql_entry(
            {
                "operationName": "GetBoundedPlace",
                "variables": {"placeId": TARGET_ID, "limit": 25, "year": 2026},
                "query": (
                    "query GetBoundedPlace($placeId: ID!) { "
                    "business(id: $placeId, limit: 10, year: 2026) { id count } }"
                ),
            }
        )

        result = extract_public_place_api_templates(
            har_document(
                unknown_variable,
                unknown_string_variable,
                unknown_argument,
                unknown_default,
                unknown_variable_reference,
                wrong_approved_variable_reference,
                unknown_compound_argument,
                ordinary_integers,
            ),
            TARGET_ID,
        )

        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["operation_name"], "GetBoundedPlace")
        self.assertEqual(result["excluded_counts"]["WRONG_PLACE_SCOPE"], 7)
        self.assert_private_values_absent(result)

    def test_rest_path_is_substituted_for_each_exact_allowlisted_route(self):
        result = extract_public_place_api_templates(
            har_document(*(rest_entry(route) for route in ("type", "marker", "summary"))), TARGET_ID
        )

        self.assertEqual(len(result["candidates"]), 3)
        for route, candidate in zip(("type", "marker", "summary"), result["candidates"]):
            self.assertEqual(candidate["method"], "GET")
            self.assertEqual(
                candidate["endpoint"],
                f"https://map.naver.com/p/api/place/{route}/$PUBLIC_PLACE_ID",
            )
            self.assertEqual(candidate["request_template"]["path"], f"/p/api/place/{route}/$PUBLIC_PLACE_ID")
            self.assertEqual(candidate["place_id_binding_paths"], ["$.path"])
            self.assertEqual(candidate["status"], "VERIFIED")
        self.assert_private_values_absent(result)

    def test_response_values_are_discarded_but_keys_schema_and_target_paths_remain(self):
        response = {
            "data": {
                "business": {
                    "id": TARGET_ID,
                    "displayName": "Synthetic Store",
                    "description": REVIEW_SENTINEL,
                    "items": [{"name": "Private menu value"}],
                },
                "items": [],
            },
            "meta": {"requestValue": SECRET_SENTINEL},
        }
        result = extract_public_place_api_templates(har_document(graphql_entry(response_body=response)), TARGET_ID)
        candidate = result["candidates"][0]

        self.assertEqual(candidate["response_top_level_keys"], ["data", "meta"])
        self.assertEqual(candidate["response_data_keys"], ["business", "items"])
        self.assertIn("$.data.business.id", candidate["response_place_id_paths"])
        self.assertRegex(candidate["response_schema_fingerprint"], r"^[0-9a-f]{64}$")
        self.assertNotIn("response", candidate)
        self.assert_private_values_absent(result)

    def test_candidate_without_response_target_id_path_is_review_pending(self):
        response = {"data": {"business": {"name": "Synthetic Store"}}}
        result = extract_public_place_api_templates(har_document(graphql_entry(response_body=response)), TARGET_ID)

        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["response_place_id_paths"], [])
        self.assertEqual(result["candidates"][0]["status"], "REVIEW_PENDING")
        self.assert_private_values_absent(result)

    def test_response_scope_allowlist_accepts_graphql_entities_and_rest_place_payloads(self):
        graphql_response = {
            "data": {
                "place": {"id": TARGET_ID},
                "business": {"placeId": TARGET_ID},
                "restaurant": {"id": TARGET_ID},
                "store": {"placeId": TARGET_ID},
            }
        }
        rest_response = {
            "placeId": TARGET_ID,
            "place": {"id": TARGET_ID},
            "data": {
                "id": TARGET_ID,
                "business": {"placeId": TARGET_ID},
                "restaurant": {"id": TARGET_ID},
                "store": {"placeId": TARGET_ID},
            },
        }

        result = extract_public_place_api_templates(
            har_document(
                graphql_entry(response_body=graphql_response),
                rest_entry(response_body=rest_response),
            ),
            TARGET_ID,
        )

        graphql_candidate, rest_candidate = result["candidates"]
        self.assertEqual(
            graphql_candidate["response_place_id_paths"],
            [
                "$.data.business.placeId",
                "$.data.place.id",
                "$.data.restaurant.id",
                "$.data.store.placeId",
            ],
        )
        self.assertEqual(
            rest_candidate["response_place_id_paths"],
            [
                "$.data.business.placeId",
                "$.data.id",
                "$.data.restaurant.id",
                "$.data.store.placeId",
                "$.place.id",
                "$.placeId",
            ],
        )
        self.assertEqual(
            [item["status"] for item in result["candidates"]],
            ["VERIFIED", "VERIFIED"],
        )
        self.assert_private_values_absent(result)

        wrong_result = extract_public_place_api_templates(
            har_document(
                graphql_entry(response_body={"data": {"restaurant": {"id": OTHER_ID}}}),
                rest_entry(response_body={"data": {"store": {"placeId": OTHER_ID}}}),
            ),
            TARGET_ID,
        )
        self.assertEqual(wrong_result["candidates"], [])
        self.assertEqual(wrong_result["excluded_counts"]["WRONG_PLACE_SCOPE"], 2)
        self.assert_private_values_absent(wrong_result)

    def test_graphql_metadata_error_root_tracking_and_unrelated_ids_are_not_verification(self):
        echo_responses = (
            {"meta": {"placeId": TARGET_ID}},
            {"errors": [{"extensions": {"placeId": TARGET_ID}}]},
            {"id": TARGET_ID},
            {"data": {"tracking": {"id": TARGET_ID}}},
            {"data": {"seller": {"placeId": TARGET_ID}}},
        )

        result = extract_public_place_api_templates(
            har_document(*(graphql_entry(response_body=response) for response in echo_responses)),
            TARGET_ID,
        )

        self.assertEqual(len(result["candidates"]), len(echo_responses))
        for candidate in result["candidates"]:
            self.assertEqual(candidate["response_place_id_paths"], [])
            self.assertEqual(candidate["status"], "REVIEW_PENDING")
        self.assert_private_values_absent(result)

    def test_rest_metadata_and_error_echo_ids_are_not_verification(self):
        result = extract_public_place_api_templates(
            har_document(
                rest_entry(response_body={"meta": {"placeId": TARGET_ID}}),
                rest_entry(response_body={"errors": [{"extensions": {"placeId": TARGET_ID}}]}),
            ),
            TARGET_ID,
        )

        self.assertEqual(len(result["candidates"]), 2)
        for candidate in result["candidates"]:
            self.assertEqual(candidate["response_place_id_paths"], [])
            self.assertEqual(candidate["status"], "REVIEW_PENDING")
        self.assert_private_values_absent(result)

    def test_mutation_auth_and_explicit_individual_review_are_excluded_but_generic_items_are_safe(self):
        mutation = graphql_entry(
            {
                "operationName": "UpdatePlace",
                "variables": {"placeId": TARGET_ID},
                "query": "mutation UpdatePlace($placeId: ID!) { updatePlace(id: $placeId) { id } }",
            }
        )
        auth = graphql_entry(
            {
                "operationName": "LoginPlace",
                "variables": {"placeId": TARGET_ID},
                "query": "query LoginPlace($placeId: ID!) { session(placeId: $placeId) { id token } }",
            }
        )
        review = graphql_entry(
            {
                "operationName": "getVisitorReviews",
                "variables": {"placeId": TARGET_ID},
                "query": "query getVisitorReviews($placeId: ID!) { visitorReviews(placeId: $placeId) { reviewItems { id } } }",
            }
        )
        safe_items = graphql_entry(
            {
                "operationName": "GetPlaceItems",
                "variables": {"placeId": TARGET_ID},
                "query": "query GetPlaceItems($placeId: ID!) { business(id: $placeId) { id items { name } } }",
            },
            {"data": {"business": {"id": TARGET_ID, "items": [{"name": "Synthetic Store"}]}}},
        )

        result = extract_public_place_api_templates(
            har_document(mutation, auth, review, safe_items), TARGET_ID
        )

        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["operation_name"], "GetPlaceItems")
        self.assertEqual(result["excluded_counts"]["MUTATION_OPERATION"], 1)
        self.assertEqual(result["excluded_counts"]["SENSITIVE_OPERATION"], 1)
        self.assertEqual(result["excluded_counts"]["REVIEW_OPERATION"], 1)
        self.assert_private_values_absent(result)

    def test_graphql_batch_response_must_have_same_length_and_dict_items(self):
        operations = [
            {
                "operationName": "GetPlace",
                "variables": {"placeId": TARGET_ID},
                "query": "query GetPlace($placeId: ID!) { business(id: $placeId) { id } }",
            },
            {
                "operationName": "GetPlaceType",
                "variables": {"placeId": TARGET_ID},
                "query": "query GetPlaceType($placeId: ID!) { business(id: $placeId) { id category } }",
            },
        ]
        mismatch = graphql_entry(operations, [{"data": {"business": {"id": TARGET_ID}}}])

        result = extract_public_place_api_templates(har_document(mismatch), TARGET_ID)

        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["excluded_counts"]["BATCH_LENGTH_MISMATCH"], 1)
        self.assert_private_values_absent(result)

    def test_duplicate_nan_depth_node_and_size_limits_are_excluded_without_leaks(self):
        duplicate = graphql_entry(
            request_text=(
                '{"operationName":"GetPlace","variables":{"placeId":"'
                + TARGET_ID
                + '","placeId":"DUPLICATE-SECRET-SENTINEL"},'
                '"query":"query GetPlace($placeId: ID!){business(id:$placeId){id}}"}'
            )
        )
        non_finite = graphql_entry(
            request_text=(
                '{"operationName":"GetPlace","variables":{"placeId":"'
                + TARGET_ID
                + '","limit":NaN},'
                '"query":"query GetPlace($placeId: ID!){business(id:$placeId){id}}"}'
            )
        )
        oversized = graphql_entry(request_text="SIZE-SECRET-SENTINEL")

        duplicate_result = extract_public_place_api_templates(har_document(duplicate), TARGET_ID)
        non_finite_result = extract_public_place_api_templates(har_document(non_finite), TARGET_ID)
        with mock.patch.object(template_module, "_MAX_JSON_BODY_BYTES", 8):
            size_result = extract_public_place_api_templates(har_document(oversized), TARGET_ID)
        deeply_nested = graphql_entry(response_body={"data": {"a": {"b": {"id": TARGET_ID}}}})
        with mock.patch.object(template_module, "_MAX_JSON_DEPTH", 2):
            depth_result = extract_public_place_api_templates(har_document(deeply_nested), TARGET_ID)
        many_nodes = graphql_entry(response_body={"data": {"id": TARGET_ID, "a": 1, "b": 2}})
        with mock.patch.object(template_module, "_MAX_JSON_NODES", 3):
            node_result = extract_public_place_api_templates(har_document(many_nodes), TARGET_ID)

        for result in (duplicate_result, non_finite_result, size_result, depth_result, node_result):
            self.assertEqual(result["candidates"], [])
            serialized = json.dumps(result, ensure_ascii=False)
            for forbidden in (
                TARGET_ID,
                "DUPLICATE-SECRET-SENTINEL",
                "SIZE-SECRET-SENTINEL",
            ):
                self.assertNotIn(forbidden, serialized)
        self.assertEqual(duplicate_result["excluded_counts"]["INVALID_JSON_BODY"], 1)
        self.assertEqual(non_finite_result["excluded_counts"]["INVALID_JSON_BODY"], 1)
        self.assertEqual(size_result["excluded_counts"]["JSON_BODY_LIMIT"], 1)
        self.assertEqual(depth_result["excluded_counts"]["JSON_BODY_LIMIT"], 1)
        self.assertEqual(node_result["excluded_counts"]["JSON_BODY_LIMIT"], 1)

    def test_wrong_mixed_or_unapproved_scope_is_excluded(self):
        wrong = graphql_entry(
            {
                "operationName": "GetWrongPlace",
                "variables": {"placeId": OTHER_ID},
                "query": "query GetWrongPlace($placeId: ID!) { business(id: $placeId) { id } }",
            }
        )
        mixed = graphql_entry(
            {
                "operationName": "GetMixedPlace",
                "variables": {"placeId": TARGET_ID, "businessId": OTHER_ID},
                "query": "query GetMixedPlace($placeId: ID!) { business(id: $placeId) { id } }",
            }
        )
        unapproved = graphql_entry(
            {
                "operationName": "GetStorePlace",
                "variables": {"storeId": TARGET_ID},
                "query": "query GetStorePlace($storeId: ID!) { business(id: $storeId) { id } }",
            }
        )

        result = extract_public_place_api_templates(har_document(wrong, mixed, unapproved), TARGET_ID)

        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["excluded_counts"]["WRONG_PLACE_SCOPE"], 3)
        self.assert_private_values_absent(result)

    def test_raw_secrets_review_text_target_and_source_metadata_never_escape(self):
        entry = graphql_entry(response_body={"data": {"business": {"id": TARGET_ID, "description": REVIEW_SENTINEL}}})
        entry["sourcePath"] = "C:/private/REAL-HAR-PATH.har"
        result = extract_public_place_api_templates(har_document(entry), TARGET_ID)
        serialized = self.assert_private_values_absent(result)
        self.assertNotIn("REAL-HAR-PATH", serialized)
        self.assertNotIn("headers", serialized)

        for invalid_id in ("", "abc", "123?secret=" + SECRET_SENTINEL, 123):
            with self.subTest(invalid_id=type(invalid_id).__name__):
                with self.assertRaises(PublicPlaceApiTemplateError) as caught:
                    extract_public_place_api_templates(har_document(), invalid_id)  # type: ignore[arg-type]
                self.assertNotIn(SECRET_SENTINEL, str(caught.exception))
                if invalid_id:
                    self.assertNotIn(str(invalid_id), str(caught.exception))

    def test_file_entry_point_uses_validated_reader_strict_json_and_delegates(self):
        raw = json.dumps(har_document(graphql_entry())).encode("utf-8")
        fake_root = Path("C:/synthetic-project")
        fake_har = Path("C:/synthetic-external/capture.har")
        with (
            mock.patch.object(har_observations, "_approved_project_root", return_value=fake_root) as approved,
            mock.patch.object(har_observations, "_external_har_path", return_value=fake_har) as external,
            mock.patch.object(har_observations, "_read_regular_no_follow", return_value=raw) as reader,
        ):
            result = har_observations.extract_public_place_api_templates_from_har_file(
                "C:/not-read-directly/capture.har", TARGET_ID
            )

        approved.assert_called_once_with()
        external.assert_called_once_with(fake_root, "C:/not-read-directly/capture.har")
        reader.assert_called_once_with(fake_har, max_bytes=har_observations._MAX_HAR_BYTES)
        self.assertEqual(result["candidates"][0]["status"], "VERIFIED")
        self.assert_private_values_absent(result)

        duplicate_root = b'{"log":{"entries":[]},"log":{"entries":[]}}'
        with (
            mock.patch.object(har_observations, "_approved_project_root", return_value=fake_root),
            mock.patch.object(har_observations, "_external_har_path", return_value=fake_har),
            mock.patch.object(har_observations, "_read_regular_no_follow", return_value=duplicate_root),
        ):
            with self.assertRaises(har_observations.HarAnalysisError):
                har_observations.extract_public_place_api_templates_from_har_file(fake_har, TARGET_ID)


if __name__ == "__main__":
    unittest.main()
