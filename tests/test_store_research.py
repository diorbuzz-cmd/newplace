import json
import ssl
import unittest
from unittest.mock import patch

import naver_place_news.store_research as store_research

from naver_place_news.registered_place_api_runtime import RegisteredPlaceApiRuntimeError
from naver_place_news.store_research import (
    InvalidPublicPlaceUrl,
    PublicPageUnavailable,
    PublicPlaceFetcher,
    RedirectNotAllowed,
    StoreResearchService,
    claim_id_for,
    extract_public_place_id,
    extract_store_identity,
    extract_store_identity_from_visible_text,
    validate_public_place_url,
)


class FakeHeaders:
    def __init__(self, content_type="text/html", charset="utf-8"):
        self.content_type = content_type
        self.charset = charset

    def get_content_type(self):
        return self.content_type

    def get_content_charset(self):
        return self.charset


class FakeResponse:
    def __init__(self, body, final_url, *, content_type="text/html"):
        self.body = body
        self.final_url = final_url
        self.headers = FakeHeaders(content_type)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def geturl(self):
        return self.final_url

    def read(self, limit):
        return self.body[:limit]


class FakeOpener:
    def __init__(self, response):
        self.response = response
        self.last_request = None

    def open(self, request, timeout):
        self.last_request = request
        return self.response


class PublicPlaceUrlTests(unittest.TestCase):
    def test_accepts_allowlisted_https_urls_and_extracts_numeric_place_id(self):
        urls = {
            "https://m.place.naver.com/restaurant/1234567890/home": "1234567890",
            "https://map.naver.com/p/entry/place/987654321": "987654321",
            "https://place.naver.com/restaurant/13579/home": "13579",
        }
        for raw, expected_id in urls.items():
            with self.subTest(raw=raw):
                self.assertEqual(validate_public_place_url(raw), raw)
                self.assertEqual(extract_public_place_id(raw), expected_id)

    def test_rejects_non_https_credentials_ports_and_unapproved_hosts(self):
        rejected = (
            "http://m.place.naver.com/restaurant/123/home",
            "https://user:pass@m.place.naver.com/restaurant/123/home",
            "https://m.place.naver.com:444/restaurant/123/home",
            "https://evil.example/restaurant/123/home",
            "https://m.place.naver.com.evil.example/restaurant/123/home",
            "file:///etc/passwd",
            "https://localhost/restaurant/123/home",
        )
        for raw in rejected:
            with self.subTest(raw=raw), self.assertRaises(InvalidPublicPlaceUrl):
                validate_public_place_url(raw)

    def test_rejects_parser_errors_unsafe_ascii_and_raw_unicode(self):
        malformed = (
            "https://[::1/restaurant/123/home",
            "https://m.place.naver.com/restaurant/123/home\r\nX-Test: blocked",
            "https://m.place.naver.com/restaurant/123/\x7fhome",
            "https://m.place.naver.com/restaurant/123/raw space",
            r"https://m.place.naver.com/restaurant/123/raw\path",
            "https://m.place.naver.com/restaurant/123/한글",
        )
        for raw in malformed:
            with self.subTest(raw=repr(raw)), self.assertRaises(InvalidPublicPlaceUrl):
                validate_public_place_url(raw)

    def test_place_id_is_not_guessed_from_query_or_unrecognized_path(self):
        self.assertIsNone(extract_public_place_id("https://m.place.naver.com/search?query=12345"))
        self.assertIsNone(extract_public_place_id("https://map.naver.com/p/search/12345"))


class StoreIdentityExtractionTests(unittest.TestCase):
    def test_extracts_public_claims_without_persisting_html_or_reviews(self):
        html = """
        <!doctype html><html><head>
          <meta property="og:title" content="해봄식당 : 네이버">
          <meta property="og:description" content="제철 채소와 집밥 메뉴를 준비합니다.">
          <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "Restaurant",
            "name": "해봄식당",
            "servesCuisine": "한식",
            "description": "제철 채소와 집밥 메뉴를 준비합니다.",
            "address": {"@type": "PostalAddress", "streetAddress": "서울시 종로구 한길 1"},
            "makesOffer": [
              {"@type": "Offer", "itemOffered": {"@type": "MenuItem", "name": "제철 비빔밥"}},
              {"@type": "Offer", "itemOffered": {"@type": "MenuItem", "name": "된장찌개"}}
            ],
            "review": [{"reviewBody": "개인 리뷰는 수집하면 안 됩니다."}]
          }
          </script>
        </head><body><p>원문 전체는 저장하지 않습니다.</p></body></html>
        """

        result = extract_store_identity(
            html,
            "https://m.place.naver.com/restaurant/1234567890/home",
            "2026-07-23T00:00:00Z",
        )

        self.assertEqual(result.status, "NEEDS_CONFIRMATION")
        self.assertEqual(result.public_place_id, "1234567890")
        self.assertEqual(result.display_name, "해봄식당")
        self.assertEqual(result.category, "한식")
        self.assertEqual(result.description, "제철 채소와 집밥 메뉴를 준비합니다.")
        self.assertEqual(result.address, "서울시 종로구 한길 1")
        self.assertEqual(result.offerings, ("제철 비빔밥", "된장찌개"))
        serialized = str(result.to_dict())
        self.assertNotIn("개인 리뷰", serialized)
        self.assertNotIn("원문 전체", serialized)
        self.assertNotIn("<script", serialized)
        self.assertEqual({claim.field for claim in result.source_claims}, {"NAME", "CATEGORY", "DESCRIPTION", "ADDRESS", "OFFERING"})
        claim_ids = [claim.to_dict()["claim_id"] for claim in result.source_claims]
        self.assertEqual(len(claim_ids), len(set(claim_ids)))
        self.assertTrue(all(len(claim_id) == 64 for claim_id in claim_ids))
        first = result.source_claims[0]
        self.assertEqual(first.to_dict()["evidence_type"], "PUBLIC_PAGE")
        self.assertEqual(first.to_dict()["claim_id"], claim_id_for(first.field, first.text, first.source_url))
        self.assertNotEqual(
            first.to_dict()["claim_id"],
            claim_id_for(first.field, first.text, first.source_url, "OWNER_FACTS"),
        )

    def test_strips_query_from_persisted_canonical_url_and_source_claims(self):
        html = (
            '<meta property="og:title" content="해봄식당">'
            '<meta property="place:category" content="한식">'
        )
        result = extract_store_identity(
            html,
            "https://m.place.naver.com/restaurant/1234567890/home?tracking=private-value",
            "2026-07-23T12:00:00Z",
        )

        self.assertEqual(
            result.canonical_url,
            "https://m.place.naver.com/restaurant/1234567890/home",
        )
        self.assertNotIn("tracking", str(result.to_dict()))
        self.assertNotIn("private-value", str(result.to_dict()))

    def test_reports_insufficient_data_when_name_or_category_is_missing(self):
        html = '<meta property="og:title" content="이름만 있는 장소 : 네이버">'
        result = extract_store_identity(
            html,
            "https://m.place.naver.com/place/123/home",
            "2026-07-23T00:00:00Z",
        )
        self.assertEqual(result.status, "INSUFFICIENT_PUBLIC_DATA")
        self.assertEqual(result.display_name, "이름만 있는 장소")
        self.assertEqual(result.category, "")

    def test_extracts_user_provided_visible_text_without_live_fetch_or_review_claims(self):
        text = """
        해봄식당
        한식
        업체 소개
        제철 채소와 집밥 메뉴를 준비합니다.
        주소
        서울시 종로구 한길 1
        메뉴
        제철 비빔밥
        된장찌개
        방문자 리뷰
        개인 리뷰는 자동 채움에 쓰면 안 됩니다.
        """

        result = extract_store_identity_from_visible_text(
            text,
            "https://map.naver.com/p/entry/place/2058545204?c=15.00,0,0,0,dh",
            "2026-07-27T00:00:00Z",
        )

        self.assertEqual(result.status, "OWNER_CONFIRMATION_REQUIRED")
        self.assertEqual(result.public_place_id, "2058545204")
        self.assertEqual(result.display_name, "해봄식당")
        self.assertEqual(result.category, "한식")
        self.assertEqual(result.description, "제철 채소와 집밥 메뉴를 준비합니다.")
        self.assertEqual(result.address, "서울시 종로구 한길 1")
        self.assertEqual(result.offerings, ("제철 비빔밥", "된장찌개"))
        self.assertEqual(result.identity_keywords, ("한식", "제철 비빔밥", "된장찌개"))
        self.assertEqual(result.source_claims, ())
        serialized = str(result.to_dict())
        self.assertNotIn("개인 리뷰", serialized)
        self.assertNotIn("방문자 리뷰", serialized)

    def test_selects_one_matching_local_business_entity_from_json_ld_graph(self):
        html = '''<html><head>
        <meta property="og:title" content="해봄식당 : 네이버">
        <script type="application/ld+json">{
          "@context":"https://schema.org",
          "@graph":[
            {"@type":"WebSite","name":"네이버 플레이스","description":"사이트 설명"},
            {"@type":"Restaurant","name":"다른식당","servesCuisine":"양식",
             "makesOffer":{"itemOffered":{"@type":"MenuItem","name":"다른 메뉴"}}},
            {"@type":"Restaurant","name":"해봄식당","servesCuisine":"한식",
             "description":"제철 재료로 집밥을 준비합니다.",
             "makesOffer":{"itemOffered":{"@type":"MenuItem","name":"제철 비빔밥"}}}
          ]
        }</script></head></html>'''
        result = extract_store_identity(
            html,
            "https://m.place.naver.com/restaurant/1234567890/home",
            "2026-07-23T00:00:00Z",
        )
        self.assertEqual(result.display_name, "해봄식당")
        self.assertEqual(result.category, "한식")
        self.assertEqual(result.description, "제철 재료로 집밥을 준비합니다.")
        self.assertEqual(result.offerings, ("제철 비빔밥",))
        self.assertNotIn("다른식당", str(result.to_dict()))
        self.assertNotIn("다른 메뉴", str(result.to_dict()))

    def test_rejects_ambiguous_same_name_local_business_entities(self):
        graph = {
            "@context": "https://schema.org",
            "@graph": [
                {"@type": "Restaurant", "name": "해봄식당", "servesCuisine": "한식", "description": "첫 번째 설명"},
                {"@type": "Restaurant", "name": "해봄식당", "servesCuisine": "일식", "description": "두 번째 설명"},
            ],
        }
        html = (
            '<meta property="og:title" content="해봄식당">'
            f'<script type="application/ld+json">{json.dumps(graph, ensure_ascii=False)}</script>'
        )

        result = extract_store_identity(
            html,
            "https://m.place.naver.com/restaurant/1234567890/home",
            "2026-07-23T12:00:00Z",
        )

        self.assertEqual(result.status, "INSUFFICIENT_PUBLIC_DATA")
        self.assertEqual(result.category, "")
        self.assertNotIn("첫 번째 설명", str(result.to_dict()))
        self.assertNotIn("두 번째 설명", str(result.to_dict()))

    def test_extraction_bounds_preview_fields_to_confirmation_contract(self):
        html = '<script type="application/ld+json">' + json.dumps(
            {
                "@type": "Restaurant",
                "name": "가" * 150,
                "servesCuisine": "한" * 150,
                "description": "설" * 700,
                "address": "주" * 400,
                "makesOffer": {"itemOffered": {"@type": "MenuItem", "name": "메" * 150}},
            },
            ensure_ascii=False,
        ) + "</script>"
        result = extract_store_identity(
            html,
            "https://m.place.naver.com/restaurant/1234567890/home",
            "2026-07-23T00:00:00Z",
        )
        self.assertLessEqual(len(result.display_name), 100)
        self.assertLessEqual(len(result.category), 100)
        self.assertLessEqual(len(result.description), 500)
        self.assertLessEqual(len(result.address), 300)
        self.assertTrue(all(len(offering) <= 100 for offering in result.offerings))
        self.assertTrue(all(len(keyword) <= 50 for keyword in result.identity_keywords))
        claims = {claim.field: claim.text for claim in result.source_claims}
        self.assertEqual(claims["NAME"], result.display_name)
        self.assertEqual(claims["CATEGORY"], result.category)

    def test_rejects_oversized_or_invalid_timestamps_and_non_allowlisted_final_url(self):
        with self.assertRaises(ValueError):
            extract_store_identity("<html></html>", "https://evil.example/123", "2026-07-23T00:00:00Z")
        with self.assertRaises(ValueError):
            extract_store_identity("<html></html>", "https://m.place.naver.com/place/123", "not-a-time")
        with self.assertRaises(ValueError):
            extract_store_identity("가" * 2_000_001, "https://m.place.naver.com/place/123", "2026-07-23T00:00:00Z")

    def test_rejects_excessive_json_ld_graph_nodes(self):
        graph = {
            "@graph": [
                {"@type": "WebSite", "name": f"node-{index}"}
                for index in range(1001)
            ]
        }
        html = f'<script type="application/ld+json">{json.dumps(graph)}</script>'

        with self.assertRaisesRegex(PublicPageUnavailable, "complex"):
            extract_store_identity(
                html,
                "https://m.place.naver.com/restaurant/1234567890/home",
                "2026-07-23T00:00:00Z",
            )

    def test_rejects_excessively_deep_json_ld_menu(self):
        menu = {"@type": "MenuItem", "name": "비빔밥"}
        for _ in range(21):
            menu = {"hasMenuSection": menu}
        business = {
            "@type": "Restaurant",
            "name": "해봄식당",
            "servesCuisine": "한식",
            "hasMenu": menu,
        }
        html = '<script type="application/ld+json">' + json.dumps(business, ensure_ascii=False) + "</script>"

        with self.assertRaisesRegex(PublicPageUnavailable, "complex"):
            extract_store_identity(
                html,
                "https://m.place.naver.com/restaurant/1234567890/home",
                "2026-07-23T00:00:00Z",
            )


class PublicPlaceFetcherTests(unittest.TestCase):
    url = "https://m.place.naver.com/restaurant/1234567890/home"
    obfuscated_map_entry_urls = (
        "https://map.naver.com/p/entry",
        "https://map.naver.com/p/%65ntry/place/2058545204",
        "https://map.naver.com/p/entry%2Fplace/2058545204",
        "https://map.naver.com/p/%252e/entry/place/2058545204",
        "https://map.naver.com/p/entry%252Fplace/2058545204",
        "https://map.naver.com/p/x/../entry/place/2058545204",
        "https://map.naver.com/p/%2e/entry/place/2058545204",
        "https://map.naver.com/p//entry/place/2058545204",
    )

    def fetcher(self, response):
        return PublicPlaceFetcher(
            opener_factory=lambda *_: FakeOpener(response),
            resolver=lambda _: ("93.184.216.34",),
        )

    def test_fetches_bounded_public_html(self):
        response = FakeResponse(b"<html><title>ok</title></html>", self.url)
        page = self.fetcher(response).fetch(self.url)
        self.assertEqual(page.final_url, self.url)
        self.assertIn("<title>ok</title>", page.html)

    def test_fetcher_uses_browser_like_public_headers_without_credentials(self):
        opener = FakeOpener(FakeResponse(b"<html></html>", "https://pcmap.place.naver.com/restaurant/2058545204/home"))
        fetcher = PublicPlaceFetcher(
            opener_factory=lambda *_: opener,
            resolver=lambda _: ("93.184.216.34",),
        )

        fetcher.fetch("https://pcmap.place.naver.com/restaurant/2058545204/home")

        headers = {key.casefold(): value for key, value in opener.last_request.header_items()}
        self.assertIn("mozilla/5.0", headers["user-agent"].casefold())
        self.assertIn("ko-KR", headers["accept-language"])
        self.assertNotIn("cookie", headers)
        self.assertNotIn("authorization", headers)

    def test_rejects_non_html_oversized_response_and_non_allowlisted_final_url(self):
        cases = (
            FakeResponse(b"{}", self.url, content_type="application/json"),
            FakeResponse(b"x" * 2_000_001, self.url),
        )
        for response in cases:
            with self.subTest(response=response), self.assertRaises(PublicPageUnavailable):
                self.fetcher(response).fetch(self.url)
        with self.assertRaises(RedirectNotAllowed):
            self.fetcher(FakeResponse(b"<html></html>", "https://evil.example/place/1")).fetch(self.url)

    def test_research_service_combines_fetch_and_extraction(self):
        html = '''<html><head>
        <meta property="og:title" content="해봄식당 : 네이버">
        <meta property="og:description" content="제철 메뉴를 준비합니다.">
        <script type="application/ld+json">{"@type":"Restaurant","name":"해봄식당","servesCuisine":"한식"}</script>
        </head></html>'''.encode("utf-8")
        service = StoreResearchService(fetcher=self.fetcher(FakeResponse(html, self.url)))
        result = service.research(self.url)
        self.assertEqual(result["display_name"], "해봄식당")
        self.assertEqual(result["category"], "한식")
        self.assertRegex(result["observed_at_utc"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_research_service_uses_registered_api_runtime_before_html_fetch(self):
        class FetchMustNotRun:
            def fetch(self, url):
                raise AssertionError("HTML fetch must not run when registered runtime is configured")

        class FakeRuntime:
            def __init__(self):
                self.urls = []

            def research(self, url):
                self.urls.append(url)
                return {
                    "public_place_id": "2058545204",
                    "canonical_url": "https://map.naver.com/p/entry/place/2058545204",
                    "observed_at_utc": "2026-07-28T00:00:00Z",
                    "display_name": "온담쌀국수",
                    "category": "베트남음식",
                    "description": "진한 육수와 신선한 재료로 준비합니다.",
                    "address": "경기도 안양시 동안구 시민대로 1",
                    "offerings": ["얼큰 쌀국수", "반미"],
                    "source_claims": [],
                    "identity_keywords": ["베트남음식", "얼큰 쌀국수"],
                    "keyword_reviews": [{"keyword": "음식이 맛있어요", "count": 6657}],
                    "amenities": ["포장", "예약"],
                    "ai_briefing": "베트남음식과 대표 식사 메뉴가 확인됩니다.",
                    "tone": "담백하고 친근하게",
                    "status": "NEEDS_CONFIRMATION",
                }

        runtime = FakeRuntime()
        service = StoreResearchService(fetcher=FetchMustNotRun(), api_runtime=runtime)
        result = service.research("https://map.naver.com/p/entry/place/2058545204")

        self.assertEqual(runtime.urls, ["https://map.naver.com/p/entry/place/2058545204"])
        self.assertEqual(result["display_name"], "온담쌀국수")
        self.assertEqual(result["keyword_reviews"], [{"keyword": "음식이 맛있어요", "count": 6657}])
        self.assertEqual(result["amenities"], ["포장", "예약"])

    def test_research_service_falls_back_to_pcmap_public_html_when_runtime_templates_fail(self):
        html = '''<html><head>
        <meta property="og:title" content="막삼가 을지로 : 네이버">
        <meta property="og:description" content="을지로3가역 인근 막창 전문점입니다.">
        <script type="application/ld+json">{"@type":"Restaurant","name":"막삼가 을지로","servesCuisine":"육류,고기요리"}</script>
        </head></html>'''.encode("utf-8")

        class FailingRuntime:
            def research(self, url):
                raise RegisteredPlaceApiRuntimeError("all runtime templates failed")

        url = "https://map.naver.com/p/entry/place/2058545204"
        service = StoreResearchService(
            fetcher=self.fetcher(FakeResponse(html, "https://pcmap.place.naver.com/restaurant/2058545204/home")),
            api_runtime=FailingRuntime(),
        )
        result = service.research(url)

        self.assertEqual(result["status"], "NEEDS_CONFIRMATION")
        self.assertEqual(result["public_place_id"], "2058545204")
        self.assertEqual(result["display_name"], "막삼가 을지로")
        self.assertEqual(result["category"], "육류,고기요리")
        self.assertEqual({claim["field"] for claim in result["source_claims"]}, {"NAME", "CATEGORY", "DESCRIPTION"})

    def test_extracts_pcmap_place_detail_base_identity_fields(self):
        apollo_state = {
            "PlaceDetailBase:2058545204": {
                "__typename": "PlaceDetailBase",
                "id": "2058545204",
                "name": "막삼가 을지로",
                "road": "을지로 막창 맛집 막삼가는\n을지로3가역 2호선 11번출구에서 도보 단 1분 거리에 위치해 있습니다.",
                "conveniences": ["단체 이용 가능", "무선 인터넷", "예약"],
                "category": "육류,고기요리",
                "roadAddress": "서울 중구 수표로 48-1 1,2층",
                "address": "서울 중구 을지로3가 344-1",
                "visitorReviewsTotal": 1289,
                "cafeBlogReviewsTotal": 1128,
            }
        }
        html = (
            '<html><head><meta property="og:title" content="막삼가 을지로 : 네이버">'
            '<meta property="og:image" content="https://search.pstatic.net/common/?type=f640_380&amp;src=https%3A%2F%2Fldb-phinf.pstatic.net%2Fsafe.jpg">'
            f"<script>window.__APOLLO_STATE__={json.dumps(apollo_state, ensure_ascii=False)};</script>"
            "</head></html>"
        )

        result = extract_store_identity(
            html,
            "https://pcmap.place.naver.com/restaurant/2058545204/home",
            "2026-07-28T00:00:00Z",
        )

        self.assertEqual(result.display_name, "막삼가 을지로")
        self.assertEqual(result.category, "육류,고기요리")
        self.assertEqual(result.description, "을지로 막창 맛집 막삼가는 을지로3가역 2호선 11번출구에서 도보 단 1분 거리에 위치해 있습니다.")
        self.assertEqual(result.address, "서울 중구 수표로 48-1 1,2층")
        self.assertNotIn("thumbnail_url", result.to_dict())
        self.assertEqual(result.visitor_review_count, 1289)
        self.assertEqual(result.blog_review_count, 1128)
        self.assertEqual(result.status, "NEEDS_CONFIRMATION")
        self.assertEqual({claim.field for claim in result.source_claims}, {"NAME", "CATEGORY", "DESCRIPTION", "ADDRESS"})

    def test_research_service_enriches_partial_registered_runtime_with_pcmap_public_html(self):
        apollo_state = {
            "PlaceDetailBase:2058545204": {
                "__typename": "PlaceDetailBase",
                "id": "2058545204",
                "name": "막삼가 을지로",
                "road": "을지로3가역 인근 막창 전문점입니다.",
                "conveniences": ["단체 이용 가능", "예약"],
                "category": "육류,고기요리",
                "roadAddress": "서울 중구 수표로 48-1 1,2층",
                "address": "서울 중구 을지로3가 344-1",
                "visitorReviewsTotal": 1289,
                "cafeBlogReviewsTotal": 1128,
            }
        }
        html = (
            '<html><head><meta property="og:title" content="막삼가 을지로 : 네이버">'
            '<meta property="og:image" content="https://search.pstatic.net/common/?type=f640_380&amp;src=https%3A%2F%2Fldb-phinf.pstatic.net%2Fsafe.jpg">'
            f"<script>window.__APOLLO_STATE__={json.dumps(apollo_state, ensure_ascii=False)};</script>"
            "</head></html>"
        ).encode("utf-8")

        class PartialRuntime:
            def research(self, url):
                return {
                    "public_place_id": "2058545204",
                    "canonical_url": "https://map.naver.com/p/entry/place/2058545204",
                    "observed_at_utc": "2026-07-28T00:00:00Z",
                    "display_name": "",
                    "category": "",
                    "description": "",
                    "address": "",
                    "offerings": ["막창", "떡볶이"],
                    "source_claims": [],
                    "identity_keywords": ["막창", "떡볶이"],
                    "keyword_reviews": [{"keyword": "음식이 맛있어요", "count": 1048}],
                    "amenities": [],
                    "ai_briefing": "리뷰 기반 특징이 확인됩니다.",
                    "tone": "담백하고 친근하게",
                    "status": "INSUFFICIENT_PUBLIC_DATA",
                }

        service = StoreResearchService(
            fetcher=self.fetcher(FakeResponse(html, "https://pcmap.place.naver.com/restaurant/2058545204/home")),
            api_runtime=PartialRuntime(),
        )
        result = service.research("https://map.naver.com/p/entry/place/2058545204")

        self.assertEqual(result["display_name"], "막삼가 을지로")
        self.assertEqual(result["category"], "육류,고기요리")
        self.assertEqual(result["description"], "을지로3가역 인근 막창 전문점입니다.")
        self.assertEqual(result["address"], "서울 중구 수표로 48-1 1,2층")
        self.assertNotIn("thumbnail_url", result)
        self.assertEqual(result["visitor_review_count"], 1289)
        self.assertEqual(result["blog_review_count"], 1128)
        self.assertEqual(result["offerings"], ["막창", "떡볶이"])
        self.assertEqual(result["amenities"], ["단체 이용 가능", "예약"])
        self.assertEqual(result["status"], "NEEDS_CONFIRMATION")
        self.assertIn("육류,고기요리", result["identity_keywords"])
        self.assertEqual({claim["field"] for claim in result["source_claims"] if claim["field"] != "OFFERING"}, {"NAME", "CATEGORY", "DESCRIPTION", "ADDRESS"})

    def test_research_service_does_not_fetch_map_entry_route_variants(self):
        class FetchMustNotRun:
            def fetch(self, url):
                raise AssertionError(f"fetch must not run for {url}")

        canonical_url = "https://map.naver.com/p/entry/place/2058545204"
        cases = (
            (canonical_url, canonical_url),
            (f"{canonical_url}?tracking=blocked", canonical_url),
            (f"{canonical_url}/", f"{canonical_url}/"),
        )
        service = StoreResearchService(fetcher=FetchMustNotRun())
        for url, expected_canonical_url in cases:
            with self.subTest(url=url):
                result = service.research(url)
                self.assertEqual(result["status"], "INSUFFICIENT_PUBLIC_DATA")
                self.assertEqual(result["public_place_id"], "2058545204")
                self.assertEqual(result["canonical_url"], expected_canonical_url)
                self.assertEqual(result["source_claims"], [])

        for url in self.obfuscated_map_entry_urls:
            with self.subTest(url=url):
                result = service.research(url)
                self.assertEqual(result["status"], "INSUFFICIENT_PUBLIC_DATA")
                self.assertEqual(result["source_claims"], [])

        with self.assertRaisesRegex(InvalidPublicPlaceUrl, "fragments"):
            service.research(f"{canonical_url}#blocked")

    def test_fetcher_blocks_map_entry_routes_before_dns_or_open(self):
        calls = []

        def resolver(_):
            calls.append("dns")
            return ("93.184.216.34",)

        def opener_factory(*_):
            calls.append("open")
            return FakeOpener(FakeResponse(b"<html></html>", self.url))

        base_url = "https://map.naver.com/p/entry/place/2058545204"
        for url in (
            base_url,
            f"{base_url}?tracking=blocked",
            f"{base_url}/",
            *self.obfuscated_map_entry_urls,
        ):
            with self.subTest(url=url), self.assertRaisesRegex(PublicPageUnavailable, "not permitted"):
                PublicPlaceFetcher(opener_factory=opener_factory, resolver=resolver).fetch(url)
        with self.assertRaisesRegex(InvalidPublicPlaceUrl, "fragments"):
            PublicPlaceFetcher(opener_factory=opener_factory, resolver=resolver).fetch(
                f"{base_url}#blocked"
            )
        self.assertEqual(calls, [])

    def test_fetcher_rejects_malformed_urls_before_dns_or_open(self):
        calls = []

        def resolver(_):
            calls.append("dns")
            return ("93.184.216.34",)

        def opener_factory(*_):
            calls.append("open")
            return FakeOpener(FakeResponse(b"<html></html>", self.url))

        malformed_urls = (
            "https://[::1/restaurant/123/home",
            "https://m.place.naver.com/restaurant/123/home\r\nX-Test: blocked",
            "https://m.place.naver.com/restaurant/123/\x7fhome",
            "https://m.place.naver.com/restaurant/123/raw space",
            r"https://m.place.naver.com/restaurant/123/raw\path",
            "https://m.place.naver.com/restaurant/123/한글",
        )
        fetcher = PublicPlaceFetcher(opener_factory=opener_factory, resolver=resolver)
        for url in malformed_urls:
            with self.subTest(url=repr(url)), self.assertRaises(InvalidPublicPlaceUrl):
                fetcher.fetch(url)
        self.assertEqual(calls, [])

    def test_redirect_handler_blocks_map_entry_routes_before_dns(self):
        calls = []

        def resolver(_):
            calls.append("dns")
            return ("93.184.216.34",)

        base_url = "https://map.naver.com/p/entry/place/2058545204"
        for redirected_url in (
            base_url,
            f"{base_url}?tracking=blocked",
            f"{base_url}#blocked",
            f"{base_url}/",
            *self.obfuscated_map_entry_urls,
        ):
            with self.subTest(url=redirected_url), self.assertRaisesRegex(
                RedirectNotAllowed, "not permitted"
            ):
                handler = store_research._PlaceRedirectHandler(resolver)
                handler.redirect_request(
                    store_research.Request(self.url),
                    None,
                    302,
                    "Found",
                    {},
                    redirected_url,
                )
        self.assertEqual(calls, [])

    def test_rejects_allowlisted_host_resolving_to_loopback_or_private_address(self):
        response = FakeResponse(b"<html></html>", self.url)
        for address in ("127.0.0.1", "10.0.0.5", "::1"):
            with self.subTest(address=address), self.assertRaises(InvalidPublicPlaceUrl):
                PublicPlaceFetcher(
                    opener_factory=lambda *_: FakeOpener(response),
                    resolver=lambda _, resolved=address: (resolved,),
                ).fetch(self.url)

    def test_pinned_https_connection_uses_validated_ip_and_original_tls_hostname(self):
        calls = []

        class FakeContext:
            verify_mode = ssl.CERT_REQUIRED
            check_hostname = True

            def wrap_socket(self, sock, *, server_hostname):
                calls.append((sock, server_hostname))
                return "tls-socket"

        connection = store_research._PinnedHTTPSConnection(
            "m.place.naver.com",
            pinned_addresses=("93.184.216.34",),
            timeout=5,
            context=FakeContext(),
        )
        with patch.object(store_research.socket, "create_connection", return_value="raw-socket") as connect:
            connection.connect()

        connect.assert_called_once_with(("93.184.216.34", 443), 5, None)
        self.assertEqual(calls, [("raw-socket", "m.place.naver.com")])
        self.assertEqual(connection.sock, "tls-socket")

    def test_pinned_https_handler_blocks_map_entry_routes_before_dns_or_open(self):
        calls = []

        def resolver(_):
            calls.append("dns")
            return ("93.184.216.34",)

        handler = store_research._PinnedHTTPSHandler(resolver)
        base_url = "https://map.naver.com/p/entry/place/2058545204"
        with patch.object(handler, "do_open") as do_open:
            for url in (
                base_url,
                f"{base_url}?tracking=blocked",
                f"{base_url}/",
                *self.obfuscated_map_entry_urls,
            ):
                with self.subTest(url=url), self.assertRaisesRegex(
                    PublicPageUnavailable, "not permitted"
                ):
                    handler.https_open(store_research.Request(url))
            with self.assertRaisesRegex(InvalidPublicPlaceUrl, "fragments"):
                handler.https_open(store_research.Request(f"{base_url}#blocked"))

        self.assertEqual(calls, [])
        do_open.assert_not_called()

    def test_rechecks_dns_at_connection_phase_and_rejects_rebinding(self):
        answers = iter((("93.184.216.34",), ("127.0.0.1",)))

        with self.assertRaises(InvalidPublicPlaceUrl):
            PublicPlaceFetcher(resolver=lambda _: next(answers)).fetch(self.url)

    def test_default_public_opener_disables_environment_proxy_and_uses_pinned_https(self):
        opener = store_research._build_public_opener(lambda _: ("93.184.216.34",))

        proxy_handlers = [
            handler
            for handler in opener.handlers
            if isinstance(handler, store_research.ProxyHandler)
        ]
        self.assertEqual(proxy_handlers, [])
        self.assertTrue(
            any(isinstance(handler, store_research._PinnedHTTPSHandler) for handler in opener.handlers)
        )

    def test_redirect_handler_resolves_relative_urls_and_enforces_hop_limit(self):
        handler = store_research._PlaceRedirectHandler(
            lambda _: ("93.184.216.34",),
            max_redirects=3,
        )
        request = store_research.Request(self.url)
        for index in range(3):
            redirected = handler.redirect_request(
                request,
                None,
                302,
                "Found",
                {},
                f"/restaurant/1234567890/page-{index}",
            )
            self.assertEqual(
                redirected.full_url,
                f"https://m.place.naver.com/restaurant/1234567890/page-{index}",
            )
            request = redirected
        with self.assertRaisesRegex(PublicPageUnavailable, "redirect"):
            handler.redirect_request(request, None, 302, "Found", {}, "/fourth")

        evil = store_research._PlaceRedirectHandler(lambda _: ("93.184.216.34",))
        with self.assertRaises(RedirectNotAllowed):
            evil.redirect_request(
                store_research.Request(self.url),
                None,
                302,
                "Found",
                {},
                "//evil.example/place/1",
            )


if __name__ == "__main__":
    unittest.main()
