import http.client
import io
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from naver_place_news.web_ui import (
    HOST,
    MAX_BODY_BYTES,
    REQUEST_TIMEOUT_SECONDS,
    WebUiHandler,
    _marketing_brief,
    _one_line_identity_candidates,
    create_server,
)
from naver_place_news.registered_place_api_runtime import RegisteredPlaceApiRuntimeError
from naver_place_news.subscription_ai import (
    AiBusy,
    AiOutputRejected,
    ProviderExecutionError,
    ProviderLoginRequired,
    ProviderUnavailable,
)
from naver_place_news.store_research import (
    FetchedPage,
    StoreResearchService,
    claim_id_for,
    validate_public_place_url,
)


class FakeResearchService:
    def research(self, url):
        validate_public_place_url(url)
        if url != "https://m.place.naver.com/restaurant/1234567890/home":
            raise ValueError("unexpected URL")
        result = {
            "public_place_id": "1234567890",
            "canonical_url": url,
            "observed_at_utc": "2026-07-23T00:00:00Z",
            "display_name": "해봄식당",
            "category": "한식",
            "description": "제철 채소와 집밥 메뉴를 준비합니다.",
            "address": "서울시 종로구 한길 1",
            "thumbnail_url": "https://search.pstatic.net/common/?type=f640_380&src=https%3A%2F%2Fldb-phinf.pstatic.net%2Fsafe.jpg",
            "visitor_review_count": 6657,
            "blog_review_count": 317,
            "offerings": ["제철 비빔밥", "된장찌개"],
            "source_claims": [
                {"field": "NAME", "text": "해봄식당", "source_url": url, "evidence_type": "PUBLIC_PAGE"},
                {"field": "CATEGORY", "text": "한식", "source_url": url, "evidence_type": "PUBLIC_PAGE"},
                {"field": "DESCRIPTION", "text": "제철 채소와 집밥 메뉴를 준비합니다.", "source_url": url, "evidence_type": "PUBLIC_PAGE"},
                {"field": "ADDRESS", "text": "서울시 종로구 한길 1", "source_url": url, "evidence_type": "PUBLIC_PAGE"},
                {"field": "OFFERING", "text": "제철 비빔밥", "source_url": url, "evidence_type": "PUBLIC_PAGE"},
                {"field": "OFFERING", "text": "된장찌개", "source_url": url, "evidence_type": "PUBLIC_PAGE"},
            ],
            "identity_keywords": ["한식", "제철 비빔밥"],
            "keyword_reviews": [
                {"keyword": "음식이 맛있어요", "count": 6657},
                {"keyword": "재료가 신선해요", "count": 3620},
            ],
            "amenities": ["단체석", "포장", "예약", "주차"],
            "ai_briefing": "제철 한식 메뉴와 편의 옵션을 갖춘 동네 식당입니다.",
            "tone": "담백하고 친근하게",
            "status": "NEEDS_CONFIRMATION",
        }
        for claim in result["source_claims"]:
            claim["claim_id"] = claim_id_for(claim["field"], claim["text"], claim["source_url"])
        return result

    def research_visible_text(self, url, visible_text):
        validate_public_place_url(url)
        if "해봄식당" not in visible_text:
            raise ValueError("unexpected visible text")
        return {
            "public_place_id": "2058545204",
            "canonical_url": "https://map.naver.com/p/entry/place/2058545204",
            "observed_at_utc": "2026-07-27T00:00:00Z",
            "display_name": "해봄식당",
            "category": "한식",
            "description": "제철 채소와 집밥 메뉴를 준비합니다.",
            "address": "서울시 종로구 한길 1",
            "offerings": ["제철 비빔밥", "된장찌개"],
            "source_claims": [],
            "identity_keywords": ["한식", "제철 비빔밥", "된장찌개"],
            "tone": "담백하고 친근하게",
            "status": "OWNER_CONFIRMATION_REQUIRED",
        }


class InsufficientResearchService:
    def research(self, url):
        validate_public_place_url(url)
        return {
            "public_place_id": "2058545204",
            "canonical_url": url,
            "observed_at_utc": "2026-07-26T00:00:00Z",
            "display_name": "",
            "category": "",
            "description": "",
            "address": "",
            "offerings": [],
            "source_claims": [],
            "identity_keywords": [],
            "tone": "담백하고 친근하게",
            "status": "INSUFFICIENT_PUBLIC_DATA",
        }


class InsufficientWithInvalidPlaceIdResearchService(InsufficientResearchService):
    def __init__(self, public_place_id):
        self.public_place_id = public_place_id

    def research(self, url):
        result = super().research(url)
        result["public_place_id"] = self.public_place_id
        return result


class MultiStoreInsufficientResearchService:
    def research(self, url):
        validate_public_place_url(url)
        public_place_id = url.split("/place/", 1)[1].split("?", 1)[0]
        return {
            "public_place_id": public_place_id,
            "canonical_url": f"https://map.naver.com/p/entry/place/{public_place_id}",
            "observed_at_utc": "2026-07-28T00:00:00Z",
            "display_name": "",
            "category": "",
            "description": "",
            "address": "",
            "offerings": [],
            "source_claims": [],
            "identity_keywords": [],
            "tone": "담백하고 친근하게",
            "status": "INSUFFICIENT_PUBLIC_DATA",
        }


class FixtureFetcher:
    def fetch(self, url):
        validate_public_place_url(url)
        html = '''<html><head>
        <meta property="og:title" content="해봄식당 : 네이버">
        <meta property="og:description" content="제철 재료로 한식 메뉴를 준비합니다.">
        <script type="application/ld+json">{
          "@graph": [
            {"@type":"WebSite","name":"네이버 지도"},
            {"@type":"Restaurant","name":"해봄식당","servesCuisine":"한식",
             "address":"서울시 종로구 한길 1",
             "makesOffer":{"itemOffered":{"@type":"MenuItem","name":"비빔밥"}}}
          ]
        }</script></head></html>'''
        return FetchedPage(html, url)


class FakeSubscriptionAiService:
    def __init__(self):
        self.calls = []
        self.next_error = None
        self.status_calls = 0

    def provider_statuses(self):
        self.status_calls += 1
        return [
            {"provider": "codex", "label": "Codex", "status": "READY"},
            {"provider": "claude", "label": "Claude", "status": "LOGIN_REQUIRED"},
        ]

    def start_login(self, provider_id):
        self.calls.append(("login", {"provider_id": provider_id}))
        if self.next_error is not None:
            raise self.next_error
        return {"provider": provider_id, "status": "LOGIN_STARTED"}

    def generate_materials(self, **payload):
        self.calls.append(("generate", payload))
        if self.next_error is not None:
            raise self.next_error
        if not payload["answers"]:
            return {
                "status": "NEEDS_INPUT",
                "scope": "PREVIEW_ONLY",
                "provider": payload["provider_id"],
                "model": None,
                "input_hash": "a" * 64,
                "prompt_version": "subscription-ai-materials.v1",
                "schema_version": "material-plan.v1",
                "automatic_fallback": False,
                "questions": [
                    {
                        "question_id": "signature",
                        "question": "가장 알리고 싶은 메뉴는 무엇인가요?",
                        "reason": "매장 고유 소재가 필요합니다.",
                    }
                ],
                "materials": [],
            }
        return {
            "status": "READY",
            "scope": "PREVIEW_ONLY",
            "provider": payload["provider_id"],
            "model": "fake-subscription",
            "input_hash": "b" * 64,
            "prompt_version": "subscription-ai-materials.v1",
            "schema_version": "material-plan.v1",
            "automatic_fallback": False,
            "questions": [],
            "materials": [
                {
                    "month": month,
                    "month_label": f"{month}월",
                    "title": f"{month}월 해봄식당 제철 한 끼",
                    "body": f"해봄식당의 제철 비빔밥을 담은 {month}월 식탁 이야기입니다.",
                    "evidence_ids": ["name-claim", "offering-claim"],
                }
                for month in range(1, 13)
            ],
        }

    def regenerate_month(self, **payload):
        self.calls.append(("regenerate", payload))
        if self.next_error is not None:
            raise self.next_error
        month = payload["month"]
        return {
            "status": "READY",
            "scope": "PREVIEW_ONLY",
            "provider": payload["provider_id"],
            "model": "fake-subscription",
            "input_hash": "c" * 64,
            "prompt_version": "subscription-ai-materials.v1",
            "schema_version": "material-plan.v1",
            "automatic_fallback": False,
            "questions": [],
            "material": {
                "month": month,
                "month_label": f"{month}월",
                "title": f"{month}월 해봄식당 새 제철 한 끼",
                "body": f"해봄식당의 제철 비빔밥으로 다시 만든 {month}월 식탁 이야기입니다.",
                "evidence_ids": ["name-claim", "offering-claim"],
            },
        }


class WebUiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=".")
        self.ai_service = FakeSubscriptionAiService()
        self.server = create_server(
            Path(self.temp.name) / "ui.sqlite3",
            port=0,
            research_service=FakeResearchService(),
            subscription_ai_service=self.ai_service,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None, *, skip_host=False):
        connection = http.client.HTTPConnection(HOST, self.port, timeout=3)
        encoded = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        has_explicit_host = any(name.lower() == "host" for name in (headers or {}))
        connection.putrequest(method, path, skip_host=skip_host or has_explicit_host)
        for name, value in (headers or {}).items():
            connection.putheader(name, value)
        if encoded is not None and not any(name.lower() == "content-length" for name in (headers or {})):
            connection.putheader("Content-Length", str(len(encoded)))
        connection.endheaders(encoded)
        response = connection.getresponse()
        data = response.read()
        result = response.status, dict(response.getheaders()), data
        connection.close()
        return result

    def request_bytes(self, method, path, body, headers):
        connection = http.client.HTTPConnection(HOST, self.port, timeout=5)
        connection.putrequest(method, path, skip_host=any(name.lower() == "host" for name in headers))
        for name, value in headers.items():
            connection.putheader(name, value)
        connection.putheader("Content-Length", str(len(body)))
        connection.endheaders(body)
        response = connection.getresponse()
        data = response.read()
        result = response.status, dict(response.getheaders()), data
        connection.close()
        return result

    @property
    def json_headers(self):
        return {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json",
        }

    @property
    def generation_input(self):
        return {
            "material": "여름 신메뉴는 7월 1일부터 판매합니다. 재료 소진 시 조기 종료될 수 있습니다.",
            "facts": "여름 신메뉴는 7월 1일부터 판매합니다.\n재료 소진 시 조기 종료될 수 있습니다.",
            "forbidden_terms": "무조건, 최고",
        }

    def decode_json(self, data):
        return json.loads(data.decode("utf-8"))

    def research_payload(self, url):
        return {"url": url}

    def researched_identity(self):
        status, _, body = self.request(
            "POST",
            "/api/research",
            self.research_payload("https://m.place.naver.com/restaurant/1234567890/home"),
            self.json_headers,
        )
        self.assertEqual(status, 200)
        identity = self.decode_json(body)["identity"]
        identity["confirmed"] = True
        return identity

    def test_server_binds_only_to_loopback_constant(self):
        self.assertEqual(HOST, "127.0.0.1")
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_ai_provider_status_endpoint_exposes_only_safe_status(self):
        status, _, body = self.request(
            "GET",
            "/api/ai/providers",
            headers={"Host": f"127.0.0.1:{self.port}"},
        )
        payload = self.decode_json(body)

        self.assertEqual(status, 200)
        self.assertEqual(set(payload), {"scope", "selection_mode", "credential_capture", "providers"})
        self.assertEqual(payload["selection_mode"], "MANUAL_NO_AUTO_FALLBACK")
        self.assertEqual(payload["scope"], "PREVIEW_ONLY")
        self.assertIs(payload["credential_capture"], False)
        self.assertEqual(payload["providers"][0]["status"], "READY")
        self.assertEqual(payload["providers"][1]["status"], "LOGIN_REQUIRED")
        self.assertTrue(all(set(provider) == {"provider", "label", "status"} for provider in payload["providers"]))
        serialized = json.dumps(payload, ensure_ascii=False).casefold()
        self.assertNotIn("token", serialized)
        self.assertNotIn("account", serialized)
        self.assertNotIn("path", serialized)

    def test_provider_login_starts_only_after_explicit_post_for_selected_provider(self):
        before = len(self.ai_service.calls)
        status, _, body = self.request(
            "POST",
            "/api/ai/providers/login",
            {"provider": "claude"},
            self.json_headers,
        )
        payload = self.decode_json(body)

        self.assertEqual(status, 202)
        self.assertEqual(payload, {"provider": "claude", "status": "LOGIN_STARTED", "scope": "LOCAL_AUTH_ONLY"})
        self.assertEqual(self.ai_service.calls[before:], [("login", {"provider_id": "claude"})])

        bad_status, _, bad_body = self.request(
            "POST",
            "/api/ai/providers/login",
            {"provider": "other"},
            self.json_headers,
        )
        self.assertEqual(bad_status, 400)
        self.assertEqual(self.decode_json(bad_body)["code"], "INVALID_AI_PROVIDER")
        self.assertEqual(len(self.ai_service.calls), before + 1)

    def test_provider_login_rejects_missing_origin_without_starting_process(self):
        before = len(self.ai_service.calls)

        status, _, _ = self.request(
            "POST",
            "/api/ai/providers/login",
            {"provider": "claude"},
            {
                "Host": f"127.0.0.1:{self.port}",
                "Content-Type": "application/json",
            },
        )

        self.assertEqual(status, 403)
        self.assertEqual(len(self.ai_service.calls), before)

    def test_provider_status_rejects_cross_site_fetch_metadata_before_subprocess(self):
        before = self.ai_service.status_calls

        status, _, _ = self.request(
            "GET",
            "/api/ai/providers",
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Sec-Fetch-Site": "cross-site",
            },
        )

        self.assertEqual(status, 403)
        self.assertEqual(self.ai_service.status_calls, before)

    def test_ai_materials_returns_questions_only_when_selected_service_needs_input(self):
        identity = self.researched_identity()
        status, _, body = self.request(
            "POST",
            "/api/ai/materials",
            {
                "provider": "codex",
                "identity": identity,
                "answers": [],
                "forbidden_terms": [],
            },
            self.json_headers,
        )
        payload = self.decode_json(body)

        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "NEEDS_INPUT")
        self.assertEqual(len(payload["questions"]), 1)
        self.assertEqual(payload["materials"], [])
        self.assertFalse(payload["automatic_fallback"])
        call_name, call_payload = self.ai_service.calls[-1]
        self.assertEqual(call_name, "generate")
        self.assertEqual(call_payload["provider_id"], "codex")
        self.assertEqual(call_payload["identity"]["display_name"], "해봄식당")

    def test_ai_materials_rejects_research_snapshot_tampering_before_service_call(self):
        identity = self.researched_identity()
        identity["display_name"] = "다른매장"
        before = len(self.ai_service.calls)

        status, _, body = self.request(
            "POST",
            "/api/ai/materials",
            {
                "provider": "codex",
                "identity": identity,
                "answers": [],
                "forbidden_terms": [],
            },
            self.json_headers,
        )

        self.assertEqual(status, 409)
        self.assertEqual(self.decode_json(body)["code"], "RESEARCH_SNAPSHOT_MISMATCH")
        self.assertEqual(len(self.ai_service.calls), before)

    def test_ai_month_regeneration_passes_target_month_and_preserves_existing_list(self):
        identity = self.researched_identity()
        existing = [
            {
                "month": month,
                "title": f"{month}월 해봄식당 제철 한 끼",
                "body": f"해봄식당의 제철 비빔밥 {month}월 이야기입니다.",
            }
            for month in range(1, 13)
        ]
        status, _, body = self.request(
            "POST",
            "/api/ai/materials/regenerate",
            {
                "provider": "claude",
                "identity": identity,
                "answers": [{"question_id": "signature", "answer": "제철 식재료를 먼저 이야기합니다."}],
                "forbidden_terms": [],
                "month": 5,
                "existing_materials": existing,
                "user_direction": "예약 이야기는 빼 주세요.",
            },
            self.json_headers,
        )
        payload = self.decode_json(body)

        self.assertEqual(status, 200)
        self.assertEqual(payload["material"]["month"], 5)
        call_name, call_payload = self.ai_service.calls[-1]
        self.assertEqual(call_name, "regenerate")
        self.assertEqual(call_payload["provider_id"], "claude")
        self.assertEqual(call_payload["month"], 5)
        self.assertEqual(len(call_payload["existing_materials"]), 12)

    def test_ai_errors_are_sanitized_and_never_trigger_other_provider(self):
        identity = self.researched_identity()
        request_payload = {
            "provider": "claude",
            "identity": identity,
            "answers": [],
            "forbidden_terms": [],
        }
        cases = (
            (ProviderLoginRequired("secret"), 409, "AI_LOGIN_REQUIRED"),
            (ProviderUnavailable("secret"), 503, "AI_PROVIDER_UNAVAILABLE"),
            (ProviderExecutionError("secret"), 503, "AI_PROVIDER_FAILED"),
            (AiOutputRejected("secret"), 422, "AI_OUTPUT_REJECTED"),
            (AiBusy("secret"), 409, "AI_BUSY"),
        )
        for error, expected_status, expected_code in cases:
            with self.subTest(code=expected_code):
                self.ai_service.next_error = error
                before = len(self.ai_service.calls)
                status, _, body = self.request(
                    "POST",
                    "/api/ai/materials",
                    request_payload,
                    self.json_headers,
                )
                payload = self.decode_json(body)
                self.assertEqual(status, expected_status)
                self.assertEqual(payload["code"], expected_code)
                self.assertNotIn("secret", json.dumps(payload, ensure_ascii=False))
                self.assertEqual(len(self.ai_service.calls), before + 1)
        self.ai_service.next_error = None

    def test_create_server_can_wire_registered_api_runtime_into_default_research_service(self):
        runtime = object()
        server = create_server(Path(self.temp.name) / "runtime.sqlite3", port=0, api_runtime=runtime)
        try:
            self.assertIs(server.research_service.api_runtime, runtime)
        finally:
            server.server_close()

    def test_create_server_uses_app_data_directory_for_default_ai_scratch(self):
        app_data = Path(self.temp.name).resolve() / "NaverPlaceNews"
        server = create_server(
            Path(self.temp.name) / "runtime.sqlite3",
            port=0,
            research_service=FakeResearchService(),
            app_data_dir=app_data,
        )
        try:
            providers = server.subscription_ai_service.providers
            self.assertEqual(providers["codex"].scratch_root, app_data / "runtime" / "ai")
            self.assertEqual(providers["claude"].scratch_root, app_data / "runtime" / "ai")
        finally:
            server.server_close()

    def test_contract_endpoint_exposes_frontend_backend_mismatch_markers(self):
        status, _, body = self.request("GET", "/api/contract", headers={"Host": f"127.0.0.1:{self.port}"})
        payload = self.decode_json(body)

        self.assertEqual(status, 200)
        self.assertEqual(payload["contract_version"], "LOCAL_UI_CONTRACT_V1")
        self.assertEqual(payload["research_request_keys"], ["url"])
        self.assertIn("marketing_brief", payload["research_response_keys"])
        self.assertIn("place_url", payload["required_dom_ids"])
        self.assertIn("one-line-identity", payload["required_dom_ids"])
        self.assertIn("representative-items", payload["required_dom_ids"])
        self.assertIn("customer-evidence", payload["required_dom_ids"])
        self.assertIn("visit-context", payload["required_dom_ids"])
        self.assertIn("news-material-cards", payload["required_dom_ids"])
        self.assertIn("owner_voice", payload["required_dom_ids"])
        self.assertIn("calendar-status-pass", payload["required_dom_ids"])
        self.assertIn("calendar-modal", payload["required_dom_ids"])
        self.assertIn("modal-register-button", payload["required_dom_ids"])
        self.assertIn("month-selector", payload["required_dom_ids"])
        self.assertIn("smartplace-composer", payload["required_dom_ids"])
        self.assertIn("composer-category-tabs", payload["required_dom_ids"])
        self.assertIn("media-upload", payload["required_dom_ids"])
        self.assertIn("media-preview", payload["required_dom_ids"])
        self.assertIn("composer-title", payload["required_dom_ids"])
        self.assertIn("composer-body", payload["required_dom_ids"])
        self.assertIn("composer-title-count", payload["required_dom_ids"])
        self.assertIn("composer-body-count", payload["required_dom_ids"])
        self.assertIn("composer-schedule-toggle", payload["required_dom_ids"])
        self.assertIn("composer-notice-toggle", payload["required_dom_ids"])
        self.assertIn("generation-mode-ai", payload["required_dom_ids"])
        self.assertIn("ai-provider-codex", payload["required_dom_ids"])
        self.assertIn("ai-provider-claude", payload["required_dom_ids"])
        self.assertNotIn("store-thumbnail", payload["required_dom_ids"])
        self.assertNotIn("modal-image", payload["required_dom_ids"])
        self.assertIn("generate-form", payload["forbidden_dom_ids"])
        self.assertIn("candidate-section", payload["forbidden_dom_ids"])
        self.assertIn("result-section", payload["forbidden_dom_ids"])
        self.assertIn("news_material_cards", payload["marketing_brief_sections"])
        self.assertNotIn("marketing_formula_sentences", payload["marketing_brief_sections"])
        self.assertIn("har_file", payload["forbidden_dom_ids"])
        self.assertIn("identity_description", payload["forbidden_dom_ids"])
        self.assertIn("identity_address", payload["forbidden_dom_ids"])
        self.assertFalse(payload["runtime_har_upload_required"])
        self.assertEqual(payload["subscription_ai"]["providers"], ["codex", "claude"])
        self.assertEqual(payload["subscription_ai"]["max_question_answers"], 3)
        self.assertFalse(payload["subscription_ai"]["automatic_fallback"])
        self.assertEqual(payload["subscription_ai"]["scope"], "PREVIEW_ONLY")
        self.assertEqual(payload["subscription_ai"]["materials_route"], "/api/ai/materials")
        self.assertEqual(
            payload["subscription_ai"]["regenerate_route"], "/api/ai/materials/regenerate"
        )

    def test_get_root_is_single_screen_with_accessible_safety_ui_and_security_headers(self):
        status, headers, body = self.request("GET", "/", headers={"Host": f"127.0.0.1:{self.port}"})
        text = body.decode("utf-8")
        self.assertEqual(status, 200)
        self.assertNotIn("확인된 자료를 직접 입력해 DRAFT 만들기", text)
        self.assertNotIn('id="generate-form"', text)
        self.assertNotIn('id="candidate-section"', text)
        self.assertNotIn('id="result-section"', text)
        self.assertNotIn('id="material"', text)
        self.assertNotIn('id="facts"', text)
        self.assertNotIn('id="forbidden_terms"', text)
        self.assertNotIn("후보 3개 만들기", text)
        self.assertNotIn("선택한 후보 저장", text)
        self.assertIn("승인·예약·게시하지 않습니다", text)
        self.assertIn('<link rel="icon" href="data:,">', text)
        self.assertNotIn('href="http', text)
        self.assertNotIn('src="http', text)
        self.assertNotIn("<script src=", text)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn("pstatic", headers["Content-Security-Policy"])
        self.assertIn('tabindex="-1"', text)
        self.assertNotIn("generationSequence", text)
        self.assertNotIn("selectedSaved", text)
        self.assertNotIn("이미 저장된 초안입니다", text)
        self.assertIn("prefers-reduced-motion: reduce", text)
        self.assertIn("발행 전 사람 확인", text)
        self.assertNotIn("candidate.operator_checks", text)
        self.assertIn(".preview-card small{display:block;overflow-wrap:anywhere}", text)

    def test_root_uses_toss_friendly_fintech_design_contract(self):
        status, _, body = self.request("GET", "/", headers={"Host": f"127.0.0.1:{self.port}"})
        text = body.decode("utf-8")

        self.assertEqual(status, 200)
        self.assertIn("<!-- insane-design: toss (2026-07-30) -->", text)
        self.assertIn("--toss-font-family", text)
        self.assertIn("Toss Product Sans", text)
        self.assertIn("--toss-blue:#3182F6", text)
        self.assertIn("--toss-bg:#F9FAFB", text)
        self.assertIn("--toss-text:#191F28", text)
        self.assertIn("--toss-radius-control:12px", text)
        self.assertIn("--toss-radius-card:24px", text)
        self.assertIn("--toss-shadow-card:0 8px 24px rgba(0,27,55,.08)", text)
        self.assertIn("toss-shell", text)
        self.assertIn("Friendly Fintech", text)
        self.assertIn("background:var(--toss-blue)", text)
        self.assertNotIn("insane-design: stripe", text)
        self.assertNotIn("--hds-color-brand-600", text)
        self.assertNotIn("sohne-var", text)
        self.assertNotIn("#533AFD", text)
        self.assertNotIn("rgba(255,97,24", text)

    def test_root_uses_visibly_distinct_toss_app_structure(self):
        status, _, body = self.request("GET", "/", headers={"Host": f"127.0.0.1:{self.port}"})
        text = body.decode("utf-8")

        self.assertEqual(status, 200)
        self.assertIn('data-design-version="toss-v2"', text)
        self.assertIn('class="toss-app-frame"', text)
        self.assertIn('class="toss-hero-copy"', text)
        self.assertIn('class="toss-hero-visual"', text)
        self.assertIn('class="toss-trust-row"', text)
        self.assertIn('class="toss-step-dock"', text)
        self.assertIn('class="toss-orbit-badge"', text)
        self.assertIn("TOSS UI · FRIENDLY FINTECH", text)

    def test_root_exposes_manual_template_codex_claude_generation_and_three_question_contract(self):
        status, _, body = self.request("GET", "/", headers={"Host": f"127.0.0.1:{self.port}"})
        text = body.decode("utf-8")

        self.assertEqual(status, 200)
        for marker in (
            'id="generation-mode-template"',
            'id="generation-mode-ai"',
            'id="ai-controls"',
            'id="ai-provider-codex"',
            'id="ai-provider-claude"',
            'id="ai-generate-button"',
            'id="ai-question-form"',
            'id="ai-question-list"',
            'id="ai-regenerate-direction"',
            'id="ai-error"',
            'id="ai-loading"',
            "/api/ai/providers",
            "/api/ai/materials",
            "/api/ai/materials/regenerate",
            "questions.slice(0,3)",
            "ai-regenerate-month",
            "PREVIEW_ONLY",
            "AI를 자동으로 바꾸지 않습니다",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)
        self.assertIn("기존 방식", text)
        self.assertIn("Codex", text)
        self.assertIn("Claude", text)
        self.assertNotIn("autoFallbackProvider", text)

    def test_root_exposes_first_run_subscription_setup_before_store_research(self):
        status, _, body = self.request("GET", "/", headers={"Host": f"127.0.0.1:{self.port}"})
        text = body.decode("utf-8")

        self.assertEqual(status, 200)
        for marker in (
            'id="ai-setup-panel"',
            'id="ai-setup-summary"',
            'id="setup-codex-status"',
            'id="setup-codex-action"',
            'id="setup-claude-status"',
            'id="setup-claude-action"',
            'id="setup-refresh-status"',
            'id="setup-message"',
            "각자의 AI 구독을 이 컴퓨터에서 사용합니다",
            "로그인 정보는 이 앱에 저장하지 않습니다",
            "공식 CLI 설치가 필요합니다",
            "/api/ai/providers/login",
            "function startProviderLogin",
            "loadAiProviders();",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)
        self.assertNotIn("startProviderLogin('codex');startProviderLogin('claude')", text)

    def test_root_contains_url_only_template_research_flow_and_keeps_preview_controls(self):
        status, _, body = self.request("GET", "/", headers={"Host": f"127.0.0.1:{self.port}"})
        text = body.decode("utf-8")
        self.assertEqual(status, 200)
        for marker in (
            'id="place_url"',
            'id="research-form"',
            'id="research-button" type="submit">매장정보 조사</button>',
            'id="store-name"',
            'id="store-address"',
            'id="visitor-review-count"',
            'id="blog-review-count"',
            'id="one-line-identity"',
            'id="representative-items"',
            'id="customer-evidence"',
            'id="visit-context"',
            'id="news-material-cards"',
            'id="identity_tone"',
            'id="owner_voice"',
            'id="identity-form"',
            'id="publish_year"',
            'id="calendar-status-pass"',
            'id="calendar-status-edited"',
            'id="calendar-status-blocked"',
            'id="calendar-modal"',
            'id="modal-title"',
            'id="modal-register-button"',
            "renderMarketingBrief(data.marketing_brief,data.identity_candidates)",
            "renderNewsMaterialCards",
            "12개월 새소식 소재",
            "const identityKeywords=Array.isArray(identityPreview.identity_keywords)",
            "source_claims:Array.isArray(identityPreview.source_claims)?identityPreview.source_claims:[]",
            "openCalendarModal(month)",
            "스마트플레이스 미리보기",
            "네이버에 발행하지 않음",
            "각 월의 제목·본문·사진을 확인하고",
            "PREVIEW_ONLY",
            "이 정체성으로 12개월 초안 만들기",
            "post('/api/calendar'",
            "error.code=data.code||''",
            "refreshIdentityForCalendar()",
            "error.code==='RESEARCH_SNAPSHOT_MISMATCH'",
            "조사 결과를 새로 확인하는 중입니다",
            'id="month-selector"',
            'id="smartplace-composer"',
            'id="composer-category-tabs"',
            'id="media-upload" type="file" accept="image/*,video/*" multiple',
            'id="media-preview"',
            'id="composer-title"',
            'maxlength="40" minlength="5"',
            'id="composer-body"',
            'maxlength="1000" minlength="10"',
            'id="composer-title-count"',
            'id="composer-body-count"',
            'id="composer-schedule-toggle"',
            'id="composer-notice-toggle"',
            "사진·동영상을 올리고",
            "업로드 가능한 사진 및 동영상 파일 형식",
            "고객에게 알리고 싶은 공지, 소식, 근황을 자유롭게 적어주세요.",
            "일정을 설정할 수 있어요",
            "공지로 등록하시겠어요?",
            "사진은 이 브라우저에서만 미리보기로 보관됩니다",
            "function selectMonthDraft",
            "function saveCurrentComposerDraft",
            "function renderSmartplaceComposer",
            "function renderMediaPreview",
            "FileReader",
            "monthlyEditorState",
            "currentNewsMaterialCards",
        ):
            self.assertIn(marker, text)
        self.assertNotIn("12개월 초안 생성은 다음 단계에서 연결됩니다", text)
        self.assertEqual(text.count('id="place_url"'), 1)
        for removed_marker in (
            'id="har_file"',
            'id="identity_description"',
            'id="identity_address"',
            "공개 소개",
            "공개 주소",
            "readHarFileBase64",
            'id="bookmarklet-link"',
            'id="visible_text"',
            'id="visible-text-button"',
            'id="network-capture-button"',
            'id="store-thumbnail"',
            'id="store-thumbnail-img"',
            'id="modal-image"',
            "브라우저 자동 수집",
            "Live",
            "이미지 최대 5장",
            "이미지 미사용",
            "marketing-formula-sentences",
            "마케팅 공식 문장 3개",
            "item.draft_direction",
            "item.title_candidates",
            "item.label||",
            "item.mood",
            "근거: ",
            "각 초안의 근거와 QA를 확인하고",
            "근거 ·",
            "운영자 확인 ·",
            "return {...identityPreview",
        ):
            self.assertNotIn(removed_marker, text)
        self.assertIn("매번 HAR 파일을 첨부하지 않습니다", text)
        self.assertIn("function resetIdentityPreview()", text)
        self.assertIn("identityPreview=null", text)
        self.assertIn("$('#identity-section').hidden=true", text)
        self.assertIn("$('#monthly-results').replaceChildren()", text)
        self.assertIn("OWNER_CONFIRMATION_REQUIRED", text)
        self.assertIn("OWNER_FACTS_NEEDS_CONFIRMATION", text)
        self.assertIn("URL에서 자동 확인하지 못했습니다", text)
        self.assertIn("ownerEditableFields", text)
        self.assertIn("display_name:$('#identity_name').value.trim()", text)
        self.assertIn("category:$('#identity_category').value.trim()", text)
        self.assertIn("offerings:splitTerms($('#identity_offerings').value)", text)
        self.assertIn("ownerVoice=$('#owner_voice').value.trim()", text)
        self.assertIn("tone=$('#identity_tone').value.trim()", text)
        self.assertIn("tone:[ownerVoice,tone].filter(Boolean).join", text)
        research_handler = text[text.index("$('#research-form').addEventListener"):]
        self.assertLess(
            research_handler.index("resetIdentityPreview()"),
            research_handler.index("post('/api/research',{url"),
        )

    def test_old_public_store_research_routes_do_not_exist(self):
        for path in (
            "/api/research-har",
            "/api/research-text",
            "/api/research-network",
        ):
            with self.subTest(path=path):
                status, _, _ = self.request("POST", path, {}, self.json_headers)
                self.assertEqual(status, 404)

    def test_url_only_template_research_endpoint_returns_identity_and_one_line_candidates(self):
        url = "https://m.place.naver.com/restaurant/1234567890/home"

        status, _, body = self.request(
            "POST",
            "/api/research",
            self.research_payload(url),
            self.json_headers,
        )

        self.assertEqual(status, 200)
        payload = self.decode_json(body)
        identity = payload["identity"]
        candidates = payload["identity_candidates"]
        marketing_brief = payload["marketing_brief"]
        self.assertEqual(identity["status"], "NEEDS_CONFIRMATION")
        self.assertEqual(identity["public_place_id"], "1234567890")
        self.assertEqual(identity["display_name"], "해봄식당")
        self.assertEqual(identity["category"], "한식")
        self.assertNotIn("thumbnail_url", identity)
        self.assertEqual(identity["visitor_review_count"], 6657)
        self.assertEqual(identity["blog_review_count"], 317)
        self.assertEqual(
            identity["keyword_reviews"],
            [
                {"keyword": "음식이 맛있어요", "count": 6657},
                {"keyword": "재료가 신선해요", "count": 3620},
            ],
        )
        self.assertEqual(identity["amenities"], ["단체석", "포장", "예약", "주차"])
        self.assertEqual(len(identity["research_id"]), 64)
        self.assertEqual(payload["source_status"], "TEMPLATE_RESPONSE_VERIFIED")
        self.assertEqual(len(candidates), 3)
        self.assertEqual({candidate["angle"] for candidate in candidates}, {"대표성", "차별점", "방문이유"})
        for candidate in candidates:
            self.assertLessEqual(candidate["char_count"], 30)
            self.assertEqual(candidate["char_count"], len(candidate["text"]))
            self.assertTrue(candidate["evidence"])

        self.assertEqual(
            set(marketing_brief),
            {
                "one_line_identity",
                "representative_items",
                "customer_evidence",
                "visit_context",
                "news_material_cards",
                "marketing_inferences_to_verify",
            },
        )
        self.assertEqual(marketing_brief["one_line_identity"]["label"], "한 줄 정체성")
        self.assertEqual(marketing_brief["one_line_identity"]["text"], candidates[0]["text"])
        self.assertLessEqual(marketing_brief["one_line_identity"]["char_count"], 30)
        self.assertEqual(
            marketing_brief["representative_items"],
            {
                "label": "대표 항목",
                "items": [
                    {"name": "제철 비빔밥", "type": "menu_or_service", "source": "registered_template_response"},
                    {"name": "된장찌개", "type": "menu_or_service", "source": "registered_template_response"},
                ],
            },
        )
        self.assertEqual(
            marketing_brief["customer_evidence"],
            {
                "label": "고객이 남긴 증거",
                "keyword_reviews": [
                    {"keyword": "음식이 맛있어요", "count": 6657},
                    {"keyword": "재료가 신선해요", "count": 3620},
                ],
            },
        )
        self.assertEqual(marketing_brief["visit_context"]["label"], "편의·방문 상황")
        self.assertEqual(marketing_brief["visit_context"]["amenities"], ["단체석", "포장", "예약", "주차"])
        material_cards = marketing_brief["news_material_cards"]
        self.assertEqual(material_cards["label"], "12개월 새소식 소재")
        self.assertEqual(len(material_cards["items"]), 12)
        self.assertEqual([item["month_label"] for item in material_cards["items"]], [f"{month}월" for month in range(1, 13)])
        combined_material_text = json.dumps(material_cards, ensure_ascii=False)
        self.assertIn("해봄식당", combined_material_text)
        self.assertIn("한식", combined_material_text)
        self.assertIn("예약", combined_material_text)
        self.assertIn("12월", combined_material_text)
        forbidden_visible_markers = (
            "감성 에세이형",
            "생활감",
            "레퍼런스 감성",
            "베끼지 않고",
            "draft_direction",
            "title_candidates",
            "fit_reason",
            "usable_facts",
            "근거 ·",
            "운영자 확인 ·",
        )
        for marker in forbidden_visible_markers:
            self.assertNotIn(marker, combined_material_text)
        for awkward in ("확인됩니다", "정보가 확인됩니다", "소식을 확인해 보세요", "새소식을 전합니다"):
            self.assertNotIn(awkward, combined_material_text)
        for item in material_cards["items"]:
            self.assertEqual(
                set(item),
                {
                    "month",
                    "month_label",
                    "title",
                    "body",
                    "evidence",
                },
            )
            self.assertGreaterEqual(len(item["title"]), 5)
            self.assertGreaterEqual(len(item["body"]), 20)
            self.assertTrue(item["evidence"])
        inferences = marketing_brief["marketing_inferences_to_verify"]
        self.assertEqual(inferences["label"], "확인이 필요한 추론")
        self.assertEqual(len(inferences["items"]), 3)
        for item in inferences["items"]:
            self.assertEqual(set(item), {"text", "reason", "confidence", "needs_confirmation"})
            self.assertTrue(item["needs_confirmation"])
            self.assertIn(item["confidence"], {"low", "medium", "high"})

        status, _, body = self.request(
            "POST",
            "/api/calendar",
            {
                "identity": identity | {"confirmed": True},
                "start_month": "2026-11",
                "forbidden_terms": [],
            },
            self.json_headers,
        )
        calendar = self.decode_json(body)
        self.assertEqual(status, 200)
        self.assertEqual(calendar["identity_evidence"], "PUBLIC_PAGE")
        self.assertEqual(len(calendar["months"]), 12)

        calendar_identity = {
            key: identity[key]
            for key in (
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
            )
        } | {"confirmed": True}
        status, _, body = self.request(
            "POST",
            "/api/calendar",
            {
                "identity": calendar_identity,
                "start_month": "2026-11",
                "forbidden_terms": [],
            },
            self.json_headers,
        )
        calendar = self.decode_json(body)
        self.assertEqual(status, 200)
        self.assertEqual(len(calendar["months"]), 12)

    def test_news_material_cards_keep_report_tone_out_of_customer_copy(self):
        identity = {
            "display_name": "막삼가 을지로",
            "category": "육류,고기요리",
            "description": "을지로 막창 맛집 막삼가는 을지로3가역 2호선 11번출구에서 도보 단 1분, 110m 거리에 위치해 있습니다.",
            "address": "서울 중구 수표로 48-1 1,2층",
            "offerings": [],
            "identity_keywords": ["육류,고기요리"],
            "amenities": ["단체 이용 가능", "예약", "무선 인터넷", "남/녀 화장실 구분", "유아의자"],
            "visitor_review_count": 1289,
            "blog_review_count": 1128,
        }

        brief = _marketing_brief(identity, _one_line_identity_candidates(identity))
        cards = brief["news_material_cards"]["items"]
        combined_text = json.dumps(cards, ensure_ascii=False)

        self.assertGreaterEqual(len(cards), 12)
        self.assertEqual([item["month_label"] for item in cards], [f"{month}월" for month in range(1, 13)])
        self.assertNotIn("1분에서", combined_text)
        self.assertNotIn("을지로 막창이", combined_text)
        self.assertNotIn("확인됩니다", combined_text)
        self.assertNotIn("정보가 확인됩니다", combined_text)
        self.assertNotIn("예약가", combined_text)
        self.assertNotIn("예약를", combined_text)
        self.assertNotIn("감성 에세이형", combined_text)
        self.assertNotIn("생활감", combined_text)
        self.assertNotIn("레퍼런스", combined_text)
        self.assertNotIn("베끼지 않고", combined_text)
        self.assertNotIn("draft_direction", combined_text)
        self.assertIn("도보 1분", combined_text)
        self.assertIn("막삼가 을지로", combined_text)
        self.assertIn("미리 살펴봐", combined_text)
        self.assertIn("먼저 챙겨", combined_text)
        self.assertIn("불판", combined_text)
        self.assertIn("골목", combined_text)

    def test_research_rejects_har_payload_because_runtime_uses_registered_template(self):
        status, _, body = self.request(
            "POST",
            "/api/research",
            {"url": "https://map.naver.com/p/entry/place/2058545204", "har_base64": "abc"},
            self.json_headers,
        )

        self.assertEqual(status, 400)
        self.assertEqual(self.decode_json(body)["code"], "REQUEST_ERROR")

    def test_har_research_rejects_invalid_url_with_public_url_code(self):
        status, _, body = self.request(
            "POST",
            "/api/research",
            self.research_payload("https://evil.example/p/entry/place/2058545204"),
            self.json_headers,
        )

        self.assertEqual(status, 400)
        self.assertEqual(self.decode_json(body)["code"], "INVALID_PUBLIC_PLACE_URL")

    def test_research_runtime_failure_returns_pcmap_identity_not_generic_500(self):
        class FailingRuntime:
            def research(self, url):
                raise RegisteredPlaceApiRuntimeError("all runtime templates failed")

        self.server.research_service = StoreResearchService(
            fetcher=FixtureFetcher(), api_runtime=FailingRuntime()
        )
        status, _, body = self.request(
            "POST",
            "/api/research",
            {"url": "https://map.naver.com/p/entry/place/2058545204"},
            self.json_headers,
        )
        data = self.decode_json(body)

        self.assertEqual(status, 200)
        self.assertEqual(data["identity"]["status"], "NEEDS_CONFIRMATION")
        self.assertEqual(data["identity"]["public_place_id"], "2058545204")
        self.assertEqual(data["identity"]["display_name"], "해봄식당")
        self.assertNotEqual(data.get("code"), "REQUEST_ERROR")

    def test_research_then_confirmed_identity_generates_twelve_months_through_http(self):
        url = "https://m.place.naver.com/restaurant/1234567890/home"
        status, _, body = self.request("POST", "/api/research", self.research_payload(url), self.json_headers)
        self.assertEqual(status, 200)
        identity = self.decode_json(body)["identity"]
        self.assertEqual(identity["status"], "NEEDS_CONFIRMATION")
        self.assertEqual(identity["display_name"], "해봄식당")
        self.assertEqual(len(identity["research_id"]), 64)

        status, _, body = self.request(
            "POST",
            "/api/calendar",
            {
                "identity": identity | {"confirmed": True},
                "start_month": "2026-11",
                "forbidden_terms": ["최고", "무조건"],
            },
            self.json_headers,
        )
        self.assertEqual(status, 200)
        calendar = self.decode_json(body)
        self.assertEqual(calendar["scope"], "PREVIEW_ONLY")
        self.assertEqual(
            [item["year_month"] for item in calendar["months"]],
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
        self.assertEqual(sum(len(item["candidates"]) for item in calendar["months"]), 36)

    def test_calendar_without_confirmation_returns_identity_not_confirmed_code(self):
        url = "https://m.place.naver.com/restaurant/1234567890/home"
        _, _, body = self.request("POST", "/api/research", self.research_payload(url), self.json_headers)
        identity = self.decode_json(body)["identity"]

        status, _, body = self.request(
            "POST",
            "/api/calendar",
            {"identity": identity, "start_month": "2026-11", "forbidden_terms": []},
            self.json_headers,
        )
        error = self.decode_json(body)
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "IDENTITY_NOT_CONFIRMED")

    def test_calendar_rejects_tampered_research_snapshot(self):
        url = "https://m.place.naver.com/restaurant/1234567890/home"
        _, _, body = self.request("POST", "/api/research", self.research_payload(url), self.json_headers)
        identity = self.decode_json(body)["identity"]
        mutations = {
            "public_place_id": "9999999999",
            "canonical_url": "https://m.place.naver.com/restaurant/9999999999/home",
            "observed_at_utc": "2026-07-24T00:00:00Z",
            "source_claims": [],
            "status": "CONFIRMED",
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                tampered = identity | {field: value, "confirmed": True}
                status, _, response_body = self.request(
                    "POST",
                    "/api/calendar",
                    {"identity": tampered, "start_month": "2026-11", "forbidden_terms": []},
                    self.json_headers,
                )
                error = self.decode_json(response_body)
                self.assertEqual(status, 409)
                self.assertEqual(error["code"], "RESEARCH_SNAPSHOT_MISMATCH")

    def test_research_returns_machine_readable_invalid_url_code(self):
        status, _, body = self.request(
            "POST",
            "/api/research",
            self.research_payload("https://evil.example/place/123"),
            self.json_headers,
        )
        error = self.decode_json(body)
        self.assertEqual(status, 400)
        self.assertEqual(error["code"], "INVALID_PUBLIC_PLACE_URL")

    def test_research_maps_malformed_urls_to_invalid_url_without_internal_error(self):
        malformed_urls = (
            "https://[::1/restaurant/123/home",
            "https://m.place.naver.com/restaurant/123/home\r\nX-Test: blocked",
            "https://m.place.naver.com/restaurant/123/\x7fhome",
            "https://m.place.naver.com/restaurant/123/raw space",
            r"https://m.place.naver.com/restaurant/123/raw\path",
            "https://m.place.naver.com/restaurant/123/한글",
        )
        for url in malformed_urls:
            with self.subTest(url=repr(url)):
                status, _, body = self.request(
                    "POST",
                    "/api/research",
                    self.research_payload(url),
                    self.json_headers,
                )
                error = self.decode_json(body)
                self.assertEqual(status, 400)
                self.assertEqual(error["code"], "INVALID_PUBLIC_PLACE_URL")

    def test_research_rejects_insufficient_data_without_a_numeric_place_id(self):
        for public_place_id in (None, "", "not-numeric"):
            with self.subTest(public_place_id=public_place_id):
                self.server.research_service = InsufficientWithInvalidPlaceIdResearchService(public_place_id)
                status, _, body = self.request(
                    "POST",
                    "/api/research",
                    self.research_payload("https://map.naver.com/p/entry/place/2058545204"),
                    self.json_headers,
                )
                error = self.decode_json(body)
                self.assertEqual(status, 422)
                self.assertEqual(error["code"], "INSUFFICIENT_PUBLIC_DATA")

    def test_research_allows_bounded_owner_confirmation_when_public_identity_data_is_insufficient(self):
        self.server.research_service = InsufficientResearchService()
        url = "https://map.naver.com/p/entry/place/2058545204"
        status, _, body = self.request(
            "POST",
            "/api/research",
            self.research_payload(url),
            self.json_headers,
        )
        identity = self.decode_json(body)["identity"]
        self.assertEqual(status, 200)
        self.assertEqual(identity["status"], "OWNER_CONFIRMATION_REQUIRED")
        self.assertEqual(identity["public_place_id"], "2058545204")
        self.assertEqual(identity["canonical_url"], url)
        self.assertEqual(identity["source_claims"], [])
        self.assertEqual(len(identity["research_id"]), 64)

        owner_confirmed = identity | {
            "display_name": "사용자 확인 매장",
            "category": "사용자 확인 업종",
            "description": "사용자가 확인한 공개 소개입니다.",
            "address": "울산광역시 남구 확인로 1",
            "offerings": ["체형 상담", "움직임 수업"],
            "identity_keywords": ["회복", "움직임"],
            "tone": "차분하고 전문적으로",
            "confirmed": True,
        }
        captured = {}
        calendar_generator = self.server.calendar_generator

        class CapturingCalendarGenerator:
            def generate(self, request):
                captured["claims"] = request.identity.source_claims
                return calendar_generator.generate(request)

        self.server.calendar_generator = CapturingCalendarGenerator()
        status, _, body = self.request(
            "POST",
            "/api/calendar",
            {
                "identity": owner_confirmed,
                "start_month": "2026-11",
                "forbidden_terms": [],
            },
            self.json_headers,
        )
        calendar = self.decode_json(body)
        self.assertEqual(status, 200)
        self.assertEqual(calendar["identity_evidence"], "OWNER_CONFIRMED")
        self.assertEqual(calendar["owner_facts_revision"], 1)
        stored = self.server.repository.get_latest_owner_facts("2058545204")
        self.assertEqual(stored["description"], "사용자가 확인한 공개 소개입니다.")
        self.assertEqual(stored["offerings"], ["체형 상담", "움직임 수업"])
        self.assertEqual({claim.evidence_type for claim in captured["claims"]}, {"OWNER_FACTS"})
        combined = " ".join(
            candidate["title"] + " " + candidate["body"]
            for month in calendar["months"]
            for candidate in month["candidates"]
        )
        self.assertIn("사용자 확인 매장", combined)
        self.assertIn("사용자 확인 업종", combined)
        self.assertIn("사용자가 확인한", combined)
        self.assertNotIn("매장 소개에는", combined)
        self.assertNotIn("매장 안내에서", combined)
        operator_checks = {
            check
            for month in calendar["months"]
            for candidate in month["candidates"]
            for check in candidate["operator_checks"]
        }
        self.assertIn("사용자가 확인한 Owner Facts가 현재도 유효한지 확인", operator_checks)
        self.assertNotIn("공개 정보가 현재도 유효한지 확인", operator_checks)

    def test_research_marketing_brief_uses_representative_item_when_name_and_category_are_missing(self):
        class PartialRegisteredRuntimeService:
            def research(self, url):
                validate_public_place_url(url)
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
                    "identity_keywords": ["막창"],
                    "keyword_reviews": [{"keyword": "음식이 맛있어요", "count": 1246}],
                    "amenities": [],
                    "ai_briefing": "사용자 리뷰를 바탕으로 주요 특징을 요약했습니다.",
                    "tone": "담백하고 친근하게",
                    "status": "INSUFFICIENT_PUBLIC_DATA",
                }

        self.server.research_service = PartialRegisteredRuntimeService()
        status, _, body = self.request(
            "POST",
            "/api/research",
            self.research_payload("https://map.naver.com/p/entry/place/2058545204"),
            self.json_headers,
        )
        payload = self.decode_json(body)

        self.assertEqual(status, 200)
        self.assertEqual(payload["identity"]["status"], "OWNER_CONFIRMATION_REQUIRED")
        self.assertEqual(payload["marketing_brief"]["one_line_identity"]["text"], "막창")
        self.assertEqual(payload["marketing_brief"]["representative_items"]["items"][0]["name"], "막창")
        self.assertEqual(payload["marketing_brief"]["customer_evidence"]["keyword_reviews"][0]["keyword"], "음식이 맛있어요")

    def test_owner_confirmation_cannot_change_url_place_id_or_snapshot_fields(self):
        self.server.research_service = InsufficientResearchService()
        url = "https://map.naver.com/p/entry/place/2058545204"
        _, _, body = self.request("POST", "/api/research", self.research_payload(url), self.json_headers)
        identity = self.decode_json(body)["identity"]
        owner_values = {
            "display_name": "사용자 확인 매장",
            "category": "사용자 확인 업종",
            "description": "사용자가 확인한 소개",
            "address": "사용자가 확인한 주소",
            "offerings": ["사용자가 확인한 상품"],
            "identity_keywords": ["사용자 확인"],
            "tone": "차분하게",
            "confirmed": True,
        }
        mutations = {
            "public_place_id": "9999999999",
            "canonical_url": "https://map.naver.com/p/entry/place/9999999999",
            "observed_at_utc": "2026-07-27T00:00:00Z",
            "source_claims": [{"untrusted": "claim"}],
            "status": "NEEDS_CONFIRMATION",
            "owner_facts_revision": 999,
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                status, _, response_body = self.request(
                    "POST",
                    "/api/calendar",
                    {
                        "identity": identity | owner_values | {field: value},
                        "start_month": "2026-11",
                        "forbidden_terms": [],
                    },
                    self.json_headers,
                )
                self.assertEqual(status, 409)
                self.assertEqual(self.decode_json(response_body)["code"], "RESEARCH_SNAPSHOT_MISMATCH")

    def test_saved_owner_facts_auto_fill_on_the_next_research_and_create_a_new_revision(self):
        self.server.research_service = InsufficientResearchService()
        url = "https://map.naver.com/p/entry/place/2058545204"
        _, _, body = self.request("POST", "/api/research", self.research_payload(url), self.json_headers)
        first = self.decode_json(body)["identity"]
        first_confirmed = first | {
            "display_name": "회복되는공간 울산본점",
            "category": "체형교정",
            "description": "움직임과 회복을 돕는 공간입니다.",
            "address": "울산광역시 남구 예시로 1",
            "offerings": ["체형 상담", "움직임 수업"],
            "identity_keywords": ["회복", "움직임"],
            "tone": "차분하고 전문적으로",
            "confirmed": True,
        }
        status, _, body = self.request(
            "POST",
            "/api/calendar",
            {"identity": first_confirmed, "start_month": "2026-11", "forbidden_terms": []},
            self.json_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.decode_json(body)["owner_facts_revision"], 1)

        status, _, body = self.request("POST", "/api/research", self.research_payload(url), self.json_headers)
        loaded = self.decode_json(body)["identity"]
        self.assertEqual(status, 200)
        self.assertEqual(loaded["status"], "OWNER_FACTS_NEEDS_CONFIRMATION")
        self.assertEqual(loaded["owner_facts_revision"], 1)
        self.assertEqual(loaded["display_name"], "회복되는공간 울산본점")
        self.assertEqual(loaded["description"], "움직임과 회복을 돕는 공간입니다.")
        self.assertEqual(loaded["address"], "울산광역시 남구 예시로 1")
        self.assertEqual(loaded["offerings"], ["체형 상담", "움직임 수업"])
        self.assertEqual(loaded["identity_keywords"], ["회복", "움직임"])
        self.assertEqual(loaded["tone"], "차분하고 전문적으로")

        updated = loaded | {"tone": "따뜻하고 전문적으로", "confirmed": True}
        status, _, body = self.request(
            "POST",
            "/api/calendar",
            {"identity": updated, "start_month": "2026-12", "forbidden_terms": []},
            self.json_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.decode_json(body)["owner_facts_revision"], 2)
        self.assertEqual(
            self.server.repository.get_latest_owner_facts("2058545204")["tone"],
            "따뜻하고 전문적으로",
        )

    def test_two_store_owner_facts_are_isolated_across_a_b_a_url_reuse(self):
        self.server.research_service = MultiStoreInsufficientResearchService()
        urls = {
            "1111111111": "https://map.naver.com/p/entry/place/1111111111",
            "2222222222": "https://map.naver.com/p/entry/place/2222222222",
        }

        for place_id, name in (("1111111111", "A 매장"), ("2222222222", "B 매장")):
            _, _, body = self.request("POST", "/api/research", self.research_payload(urls[place_id]), self.json_headers)
            identity = self.decode_json(body)["identity"]
            status, _, body = self.request(
                "POST",
                "/api/calendar",
                {
                    "identity": identity
                    | {
                        "display_name": name,
                        "category": "확인 업종",
                        "description": f"{name} 소개",
                        "address": f"{name} 주소",
                        "offerings": [f"{name} 메뉴"],
                        "identity_keywords": [name],
                        "tone": "담백하게",
                        "confirmed": True,
                    },
                    "start_month": "2026-11",
                    "forbidden_terms": [],
                },
                self.json_headers,
            )
            self.assertEqual(status, 200, body.decode("utf-8"))

        status, _, body = self.request("POST", "/api/research", self.research_payload(urls["1111111111"]), self.json_headers)
        reloaded_a = self.decode_json(body)["identity"]
        self.assertEqual(status, 200)
        self.assertEqual(reloaded_a["public_place_id"], "1111111111")
        self.assertEqual(reloaded_a["display_name"], "A 매장")
        self.assertNotEqual(reloaded_a["display_name"], "B 매장")
        self.assertEqual(reloaded_a["owner_facts_revision"], 1)

    def test_research_rejects_unknown_har_payload_key(self):
        status, _, body = self.request(
            "POST",
            "/api/research",
            {"url": "https://m.place.naver.com/restaurant/1234567890/home", "har_base64": "not base64!!!"},
            self.json_headers,
        )
        error = self.decode_json(body)
        self.assertEqual(status, 400)
        self.assertEqual(error["code"], "REQUEST_ERROR")

    def test_generate_returns_exactly_three_candidates_through_loopback_http(self):
        status, _, body = self.request("POST", "/api/generate", self.generation_input, self.json_headers)
        payload = self.decode_json(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "GENERATED")
        self.assertEqual(len(payload["candidates"]), 3)
        self.assertEqual({item["candidate_id"] for item in payload["candidates"]},
                         {"candidate-1", "candidate-2", "candidate-3"})

    def test_select_returns_selected_title_body_and_draft_state(self):
        _, _, generated_body = self.request("POST", "/api/generate", self.generation_input, self.json_headers)
        generated = self.decode_json(generated_body)
        selected_input = {"generation_id": generated["generation_id"], "candidate_id": "candidate-2"}
        status, _, body = self.request("POST", "/api/select", selected_input, self.json_headers)
        payload = self.decode_json(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "DRAFT")
        self.assertEqual(payload["title"], generated["candidates"][1]["title"])
        self.assertEqual(payload["body"], generated["candidates"][1]["body"])
        self.assertTrue(payload["draft_id"])

        duplicate_status, _, duplicate_body = self.request(
            "POST", "/api/select", selected_input, self.json_headers
        )
        self.assertEqual(duplicate_status, 409)
        self.assertIn("이미", self.decode_json(duplicate_body)["error"])

    def test_publish_approve_schedule_and_all_other_routes_do_not_exist(self):
        for method, path in (("POST", "/api/publish"), ("POST", "/api/approve"),
                             ("POST", "/api/schedule"), ("GET", "/api/generate"),
                             ("GET", "/missing"), ("OPTIONS", "/"), ("PUT", "/")):
            with self.subTest(method=method, path=path):
                headers = self.json_headers if method == "POST" else {"Host": f"127.0.0.1:{self.port}"}
                status, _, _ = self.request(method, path, {} if method == "POST" else None, headers)
                self.assertEqual(status, 404)

    def test_rejects_wrong_host_and_cross_origin(self):
        status, _, body = self.request(
            "GET", "/", headers={"Host": "localhost:8765"}, skip_host=True
        )
        self.assertEqual(status, 403)
        self.assertIn("요청", self.decode_json(body)["error"])

        headers = self.json_headers | {"Origin": "http://evil.example"}
        status, _, body = self.request("POST", "/api/generate", self.generation_input, headers)
        self.assertEqual(status, 403)
        self.assertIn("요청", self.decode_json(body)["error"])

    def test_cross_origin_rejection_drains_only_the_declared_request_body(self):
        body = json.dumps(self.generation_input, ensure_ascii=False).encode("utf-8")
        handler = object.__new__(WebUiHandler)
        handler.command = "POST"
        handler.server = SimpleNamespace(server_address=(HOST, self.port))
        handler.headers = {
            "Host": f"{HOST}:{self.port}",
            "Origin": "http://evil.example",
            "Content-Length": str(len(body)),
        }
        handler.rfile = io.BytesIO(body + b"NEXT")
        errors = []
        handler._json_error = lambda status, message, code="REQUEST_ERROR": errors.append((status, message, code))

        self.assertFalse(handler._trusted_request())
        self.assertEqual(handler.rfile.read(), b"NEXT")
        self.assertEqual(errors, [(403, "허용되지 않은 요청입니다.", "REQUEST_ERROR")])

    def test_rejects_non_json_wrong_keys_and_malformed_json_without_traceback(self):
        headers = self.json_headers | {"Content-Type": "text/plain"}
        status, _, body = self.request("POST", "/api/generate", self.generation_input, headers)
        self.assertEqual(status, 415)

        status, _, body = self.request("POST", "/api/generate", self.generation_input | {"secret": "do-not-leak"}, self.json_headers)
        payload_text = body.decode("utf-8")
        self.assertEqual(status, 400)
        self.assertNotIn("do-not-leak", payload_text)
        self.assertNotIn("Traceback", payload_text)
        self.assertIn("error", self.decode_json(body))

        connection = http.client.HTTPConnection(HOST, self.port, timeout=3)
        connection.request("POST", "/api/generate", body=b"{broken", headers=self.json_headers)
        response = connection.getresponse()
        malformed = response.read().decode("utf-8")
        connection.close()
        self.assertEqual(response.status, 400)
        self.assertNotIn("Traceback", malformed)

    def test_rejects_body_over_one_mib_before_reading_it(self):
        self.assertEqual(MAX_BODY_BYTES, 1024 * 1024)
        headers = self.json_headers | {"Content-Length": str(MAX_BODY_BYTES + 1)}
        status, _, body = self.request("POST", "/api/generate", None, headers)
        self.assertEqual(status, 413)
        self.assertIn("error", self.decode_json(body))

    def test_incomplete_request_body_times_out_instead_of_holding_thread(self):
        self.assertLessEqual(REQUEST_TIMEOUT_SECONDS, 2)
        crlf = bytes((13, 10))
        request = crlf.join(
            (
                b"POST /api/generate HTTP/1.0",
                f"Host: 127.0.0.1:{self.port}".encode("ascii"),
                f"Origin: http://127.0.0.1:{self.port}".encode("ascii"),
                b"Content-Type: application/json",
                b"Content-Length: 100",
                b"",
                b"{",
            )
        )
        with socket.create_connection((HOST, self.port), timeout=3) as client:
            client.settimeout(3)
            client.sendall(request)
            response = b""
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    break
                response += chunk
        self.assertIn(b" 408 ", response.split(b"\r\n", 1)[0])

    def test_incomplete_request_headers_are_closed_by_server_timeout(self):
        with socket.create_connection((HOST, self.port), timeout=3) as client:
            client.settimeout(REQUEST_TIMEOUT_SECONDS + 1)
            client.sendall(b"GET / HTTP/1.0\r\nHost:")
            self.assertEqual(client.recv(1), b"")


if __name__ == "__main__":
    unittest.main()
