
from __future__ import annotations

import argparse
import hashlib
import json
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

from .browser_capture import InvalidBrowserCaptureUrl
from .draft_generation import DraftGenerationRequest, DraftGenerationService, TemplateCandidateGenerator
from .monthly_calendar import (
    IdentityNotConfirmedError,
    MonthlyCalendarRequest,
    MonthlyPreviewGenerator,
    UngroundedCandidateError,
)
from .repository import InvalidTransitionError, Repository
from .public_place_api_template import PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1
from .registered_place_api_runtime import load_default_registered_runtime
from .store_research import InvalidPublicPlaceUrl, StoreResearchService, claim_id_for
from .subscription_ai import (
    AiBusy,
    AiOutputRejected,
    ClaudeCliProvider,
    CodexCliProvider,
    ProviderExecutionError,
    ProviderLoginRequired,
    ProviderUnavailable,
    SubscriptionAiService,
)

HOST = "127.0.0.1"
MAX_BODY_BYTES = 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 1.0
_GENERATE_KEYS = frozenset(("material", "facts", "forbidden_terms"))
_SELECT_KEYS = frozenset(("generation_id", "candidate_id"))
_RESEARCH_KEYS = frozenset(("url",))
_AI_LOGIN_KEYS = frozenset(("provider",))
_AI_MATERIAL_KEYS = frozenset(("provider", "identity", "answers", "forbidden_terms"))
_AI_REGENERATE_KEYS = frozenset(
    (
        "provider",
        "identity",
        "answers",
        "forbidden_terms",
        "month",
        "existing_materials",
        "user_direction",
    )
)
_OWNER_CONFIRMATION_STATUSES = frozenset(
    ("OWNER_CONFIRMATION_REQUIRED", "OWNER_FACTS_NEEDS_CONFIRMATION")
)
_OWNER_EDITABLE_IDENTITY_KEYS = frozenset(
    (
        "display_name",
        "category",
        "description",
        "address",
        "offerings",
        "identity_keywords",
        "tone",
    )
)
_IMMUTABLE_IDENTITY_KEYS = frozenset(
    (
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
        "keyword_reviews",
        "amenities",
        "ai_briefing",
        "status",
    )
)
_CALENDAR_IDENTITY_KEYS = frozenset(
    (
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
        "confirmed",
    )
)
_AI_IDENTITY_KEYS = _CALENDAR_IDENTITY_KEYS | frozenset(("keyword_reviews", "amenities", "ai_briefing"))
_MAX_RESEARCH_SNAPSHOTS = 100
_MAX_CONCURRENT_RESEARCH = 4
R0_PREVIEW_MONTHS = 12
R0_PREVIEW_CANDIDATES_PER_MONTH = 3
PUBLISH_ENABLED = False
EXTERNAL_SUBMIT_ENABLED = False
class ResearchSnapshotMismatchError(ValueError):
    pass


class InsufficientPublicDataError(ValueError):
    pass


class InvalidAiProviderError(ValueError):
    pass


class ResearchCapacityError(RuntimeError):
    pass


def _r0_health_payload() -> dict[str, object]:
    return {
        "status": "ok",
        "health_scope": "PROCESS_LIVENESS_ONLY",
        "readiness_status": "NOT_IMPLEMENTED",
        "release_gate": "R0",
        "preview_months": R0_PREVIEW_MONTHS,
        "preview_candidates_per_month": R0_PREVIEW_CANDIDATES_PER_MONTH,
        "publish_enabled": PUBLISH_ENABLED,
        "external_submit_enabled": EXTERNAL_SUBMIT_ENABLED,
        "research_data_source": "REGISTERED_HAR_API_TEMPLATE",
        "public_place_api_template_contract": PUBLIC_PLACE_API_TEMPLATE_EXTRACTOR_V1,
        "runtime_har_upload_required": False,
    }


def _local_ui_contract_payload() -> dict[str, object]:
    return {
        "contract_version": "LOCAL_UI_CONTRACT_V1",
        "required_dom_ids": [
            "place_url",
            "research-form",
            "research-button",
            "store-name",
            "store-address",
            "visitor-review-count",
            "blog-review-count",
            "one-line-identity",
            "representative-items",
            "customer-evidence",
            "visit-context",
            "news-material-cards",
            "identity_tone",
            "owner_voice",
            "publish_year",
            "calendar-button",
            "calendar-status-pass",
            "calendar-status-edited",
            "calendar-status-blocked",
            "monthly-results",
            "month-selector",
            "smartplace-composer",
            "composer-category-tabs",
            "media-upload",
            "media-preview",
            "composer-title",
            "composer-body",
            "composer-title-count",
            "composer-body-count",
            "composer-schedule-toggle",
            "composer-notice-toggle",
            "generation-mode-template",
            "generation-mode-ai",
            "ai-provider-codex",
            "ai-provider-claude",
            "ai-generate-button",
            "ai-question-list",
            "calendar-toast",
            "calendar-modal",
            "modal-title",
            "modal-close",
            "modal-category-tabs",
            "modal-title-text",
            "modal-body-text",
            "modal-evidence",
            "modal-register-button",
        ],
        "forbidden_dom_ids": [
            "har_file",
            "identity_description",
            "identity_address",
            "generate-form",
            "candidate-section",
            "result-section",
            "material",
            "facts",
            "forbidden_terms",
            "generate-button",
            "select-button",
        ],
        "research_route": "/api/research",
        "research_request_keys": sorted(_RESEARCH_KEYS),
        "research_response_keys": [
            "identity",
            "source_status",
            "facts",
            "identity_candidates",
            "marketing_brief",
            "blocked_reason",
        ],
        "marketing_brief_sections": [
            "one_line_identity",
            "representative_items",
            "customer_evidence",
            "visit_context",
            "news_material_cards",
            "marketing_inferences_to_verify",
        ],
        "research_data_source": "REGISTERED_HAR_API_TEMPLATE",
        "runtime_har_upload_required": False,
        "subscription_ai": {
            "providers": ["codex", "claude"],
            "status_route": "/api/ai/providers",
            "materials_route": "/api/ai/materials",
            "regenerate_route": "/api/ai/materials/regenerate",
            "max_question_answers": 3,
            "automatic_fallback": False,
            "credential_capture": False,
            "scope": "PREVIEW_ONLY",
        },
    }

_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}

_HTML = r'''<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>월간 새소식 스튜디오</title>
<style>
:root{
  color-scheme:light;
  --toss-font-family:"Toss Product Sans",-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  --toss-font-family-code:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --toss-blue:#3182F6;
  --toss-blue-hover:#1B64DA;
  --toss-blue-active:#2272EB;
  --toss-blue-soft:#E8F3FF;
  --toss-bg:#F9FAFB;
  --toss-bg-muted:#F2F4F6;
  --toss-card:#FFFFFF;
  --toss-text:#191F28;
  --toss-text-secondary:#333D4B;
  --toss-muted:#6B7684;
  --toss-subtle:#8B95A1;
  --toss-border:#E5E8EB;
  --toss-border-strong:#D1D6DB;
  --toss-success:#029359;
  --toss-danger:#F04452;
  --toss-warning:#DD7D02;
  --toss-radius-control:12px;
  --toss-radius-card:24px;
  --toss-radius-module:32px;
  --toss-shadow-card:0 8px 24px rgba(0,27,55,.08);
  --toss-shadow-float:0 16px 40px rgba(0,27,55,.12);
  --toss-ease:cubic-bezier(.2,.8,.2,1);
}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;min-height:100svh;background:var(--toss-bg);color:var(--toss-text);font-family:var(--toss-font-family);font-weight:400;font-size:17px;line-height:1.55;letter-spacing:-.01em;text-rendering:optimizeLegibility}body::before{content:"";position:fixed;inset:0;pointer-events:none;background:radial-gradient(circle at 78px 90px,rgba(49,130,246,.16),transparent 260px),radial-gradient(circle at calc(100% - 90px) 160px,rgba(232,243,255,.82),transparent 340px),linear-gradient(180deg,#F9FAFB 0%,#FFFFFF 46%,#F9FAFB 100%);z-index:-2}body::after{content:"";position:fixed;inset:auto 0 0 0;height:38svh;background:linear-gradient(180deg,rgba(249,250,251,0),#F2F4F6);pointer-events:none;z-index:-3}main{width:min(100% - 40px,1180px);margin:0 auto 72px}.toss-shell{position:relative}.toss-shell::before{content:"Friendly Fintech";position:absolute;top:124px;right:18px;color:rgba(49,130,246,.08);font-size:clamp(3.6rem,12vw,10rem);font-weight:800;letter-spacing:-.08em;line-height:.82;z-index:-1;pointer-events:none}.topbar{min-height:76px;display:flex;align-items:center;justify-content:space-between;gap:24px;margin:0 auto;padding:18px 20px;border:1px solid rgba(229,232,235,.86);border-radius:0 0 var(--toss-radius-card) var(--toss-radius-card);background:rgba(255,255,255,.88);backdrop-filter:blur(10px);box-shadow:var(--toss-shadow-card)}.brand{display:flex;gap:12px;align-items:center;min-width:0}.logo{display:grid;place-items:center;width:38px;height:38px;border-radius:14px;background:var(--toss-blue);color:#FFFFFF;font-weight:800;box-shadow:0 12px 26px rgba(49,130,246,.24)}.eyebrow{display:block;color:var(--toss-blue);font-size:.72rem;font-weight:700;letter-spacing:.01em;text-transform:uppercase}.brand-title{display:block;color:var(--toss-text);font-size:1rem;font-weight:700}.pill{display:inline-flex;align-items:center;gap:8px;min-height:40px;border:1px solid #C9E2FF;border-radius:999px;background:var(--toss-blue-soft);color:var(--toss-blue-active);padding:9px 14px;font-size:.86rem;font-weight:700}.hero{position:relative;display:grid;grid-template-columns:minmax(0,1.25fr) minmax(290px,.75fr);gap:32px;align-items:center;padding:84px 0 54px}.hero>div:first-child{max-width:690px}.hero small,.section-kicker{display:inline-flex;align-items:center;gap:8px;color:var(--toss-blue);font-size:.82rem;font-weight:800;letter-spacing:-.01em}.hero h1{margin:16px 0 22px;color:var(--toss-text);font-size:clamp(3rem,7vw,5.75rem);font-weight:800;line-height:1.04;letter-spacing:-.055em}.hero p{margin:0;max-width:58ch;color:var(--toss-muted);font-size:1.1rem;font-weight:400}.stats{position:relative;display:grid;gap:0;border:1px solid var(--toss-border);border-radius:var(--toss-radius-module);background:var(--toss-card);box-shadow:var(--toss-shadow-float);overflow:hidden}.stats::before{content:"";position:absolute;inset:0;background:linear-gradient(135deg,rgba(232,243,255,.9),rgba(255,255,255,0) 48%);pointer-events:none}.stat{position:relative;display:grid;grid-template-columns:76px 1fr;align-items:center;gap:16px;min-height:106px;padding:22px 24px;border-bottom:1px solid var(--toss-border)}.stat:last-child{border-bottom:0}.stat b{display:grid;place-items:center;width:56px;height:56px;border-radius:20px;background:var(--toss-blue-soft);color:var(--toss-blue);font-family:var(--toss-font-family-code);font-size:1.9rem;font-weight:800}.stat span{color:var(--toss-text-secondary);font-size:.95rem;font-weight:700}.progress{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;padding:0;margin:0 0 30px;list-style:none}.progress li{display:grid;grid-template-columns:44px 1fr;gap:12px;align-items:center;min-height:72px;padding:14px;border:1px solid var(--toss-border);border-radius:20px;background:var(--toss-card);box-shadow:var(--toss-shadow-card);color:var(--toss-muted);font-weight:600}.progress b{display:grid;place-items:center;width:38px;height:38px;border-radius:15px;background:var(--toss-bg-muted);color:var(--toss-blue);font-family:var(--toss-font-family-code);font-weight:800}.progress .active{border-color:#C9E2FF;background:linear-gradient(180deg,#FFFFFF,var(--toss-blue-soft));color:var(--toss-text)}.progress .active b{background:var(--toss-blue);color:#FFFFFF}.progress small{color:var(--toss-subtle);font-weight:500}.workspace{display:grid;grid-template-columns:minmax(0,1fr);gap:24px}.primary-flow{display:grid;gap:24px}.card{position:relative;margin:0 0 24px;padding:32px;border:1px solid var(--toss-border);border-radius:var(--toss-radius-card);background:var(--toss-card);box-shadow:var(--toss-shadow-card)}.card h2{margin:9px 0 8px;color:var(--toss-text);font-size:clamp(2rem,4vw,3.25rem);font-weight:800;line-height:1.08;letter-spacing:-.045em}.helper{color:var(--toss-muted);font-weight:400}.url-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:12px;margin-top:24px}.input-shell{display:grid;grid-template-columns:24px 1fr;align-items:center;gap:10px;min-height:54px;border:1px solid var(--toss-border);border-radius:16px;background:#FFFFFF;padding:0 16px}.input-shell span{color:var(--toss-blue)}input,textarea,select{width:100%;border:1px solid var(--toss-border);border-radius:14px;background:#FFFFFF;color:var(--toss-text);font:inherit;font-weight:500;padding:14px 16px}textarea{min-height:116px;resize:vertical}.input-shell input{height:50px;border:0;background:transparent;padding:0}button{min-height:52px;border:1px solid transparent;border-radius:var(--toss-radius-control);padding:15px 22px;background:var(--toss-blue);color:#FFFFFF;font:700 1rem/1 var(--toss-font-family);cursor:pointer;box-shadow:none;transition:background-color .2s var(--toss-ease),border-color .2s var(--toss-ease),transform .2s var(--toss-ease),box-shadow .2s var(--toss-ease)}button:hover{background:var(--toss-blue-hover);transform:translateY(-1px)}button:disabled{background:#D1D6DB;color:#8B95A1;cursor:default;transform:none}button:active:not(:disabled){transform:translateY(0)}:focus-visible{outline:3px solid rgba(49,130,246,.28);outline-offset:3px}.error{min-height:24px;color:var(--toss-danger);font-weight:700}.loading{color:var(--toss-blue);font-weight:700}.notice{margin-top:20px;padding:14px 16px;border:1px solid #C9E2FF;border-radius:18px;background:var(--toss-blue-soft);color:var(--toss-blue-active);font-weight:600}.store-card{padding:24px;border:1px solid var(--toss-border);border-radius:22px;background:linear-gradient(180deg,#FFFFFF,#F9FAFB);box-shadow:var(--toss-shadow-card)}.store-meta h3{margin:10px 0 8px;color:var(--toss-text);font-size:2rem;font-weight:800;letter-spacing:-.04em}.store-meta p{margin:0;color:var(--toss-muted)}.review-line{display:flex;flex-wrap:wrap;gap:14px;margin-top:12px;color:var(--toss-text-secondary);font-size:.94rem}.review-line b{font-family:var(--toss-font-family-code);font-weight:800;color:var(--toss-blue)}.tag{display:inline-flex;align-items:center;min-height:28px;border:1px solid #C9E2FF;border-radius:999px;background:var(--toss-blue-soft);color:var(--toss-blue);padding:5px 10px;font-size:.8rem;font-weight:800}.identity-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-top:18px}.analysis-card{border:1px solid var(--toss-border);border-radius:22px;background:#FFFFFF;padding:20px;box-shadow:none}.analysis-card h3{display:flex;justify-content:space-between;gap:12px;margin:0 0 12px;color:var(--toss-text);font-size:1.02rem;font-weight:800}.analysis-card h3 span{color:var(--toss-blue);font-size:.76rem;font-weight:800;letter-spacing:0}.one-line-box{border:1px solid var(--toss-border);border-radius:18px;background:var(--toss-bg-muted);padding:16px;color:var(--toss-text);font-size:1.12rem;font-weight:700}.chips{display:flex;flex-wrap:wrap;gap:8px}.chip{display:inline-flex;border:1px solid var(--toss-border);border-radius:999px;background:#FFFFFF;padding:8px 10px;color:var(--toss-text-secondary);font-size:.9rem;font-weight:600}.evidence-list{display:grid;gap:2px}.evidence-row{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid var(--toss-border);padding:10px 0}.evidence-row b{font-family:var(--toss-font-family-code);font-weight:800;color:var(--toss-blue)}.material-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.material-card{position:relative;border:1px solid var(--toss-border);border-radius:22px;background:#FFFFFF;padding:18px;box-shadow:var(--toss-shadow-card);overflow:hidden}.material-card::after{content:"";position:absolute;top:-24px;right:-18px;width:110px;height:110px;border-radius:50%;background:var(--toss-blue-soft)}.material-card>*{position:relative}.material-card strong{display:block;margin:12px 0 8px;color:var(--toss-text);font-weight:800}.material-card p{margin:0;color:var(--toss-muted);font-size:.94rem}.material-card small,.material-card ul{margin-top:8px;color:var(--toss-muted)}.voice-panel{margin-top:20px;border:1px solid #C9E2FF;border-radius:var(--toss-radius-module);background:linear-gradient(180deg,#FFFFFF,#E8F3FF);color:var(--toss-text);padding:28px;box-shadow:var(--toss-shadow-card)}.voice-panel .section-kicker{color:var(--toss-blue)}.voice-panel h3{margin:6px 0 18px;font-size:1.7rem;font-weight:800;letter-spacing:-.04em}.voice-grid{display:grid;grid-template-columns:1fr 180px;gap:14px}.voice-panel label{display:block;margin:12px 0 6px;color:var(--toss-muted);font-size:.9rem;font-weight:700}.voice-panel input,.voice-panel textarea,.voice-panel select{background:#FFFFFF;border-color:var(--toss-border);color:var(--toss-text)}.voice-button{width:100%;margin-top:16px;background:var(--toss-blue);color:#FFFFFF}.muted-action{background:var(--toss-bg-muted);color:var(--toss-text-secondary);border-color:var(--toss-border)}.sidebar{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}.side-card{border:1px solid var(--toss-border);border-radius:22px;background:#FFFFFF;padding:20px;box-shadow:var(--toss-shadow-card)}.side-card.dark{background:var(--toss-text);color:#FFFFFF;border-color:var(--toss-text)}.side-card h3{margin:0 0 12px;font-weight:800}.side-list{display:grid;gap:9px;padding:0;margin:0;list-style:none}.side-list li{display:flex;gap:8px;align-items:start}.scope{display:inline-block;padding:5px 9px;border-radius:999px;background:#FFF3D6;color:var(--toss-warning);font-size:.82rem;font-weight:800}.calendar-head{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:18px;align-items:start;margin-bottom:18px}.calendar-head p{margin:4px 0 0;color:var(--toss-muted)}.calendar-stats{display:flex;gap:8px;flex-wrap:wrap}.calendar-stats span{display:inline-flex;gap:6px;align-items:center;border:1px solid var(--toss-border);border-radius:999px;background:#FFFFFF;padding:8px 11px;font-size:.84rem;font-weight:800}.calendar-stats b{font-family:var(--toss-font-family-code);color:var(--toss-blue)}.month-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}.draft-month-card{border:1px solid var(--toss-border);border-radius:22px;background:#FFFFFF;padding:18px;box-shadow:var(--toss-shadow-card);cursor:pointer;transition:border-color .2s var(--toss-ease),transform .2s var(--toss-ease),box-shadow .2s var(--toss-ease)}.draft-month-card:hover,.draft-month-card.selected{border-color:#90C2FF;box-shadow:var(--toss-shadow-float);transform:translateY(-2px)}.month-top{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}.month-index{display:flex;gap:12px;align-items:center}.month-number{display:grid;place-items:center;width:40px;height:40px;border-radius:16px;background:var(--toss-blue);color:#FFFFFF;font-family:var(--toss-font-family-code);font-weight:800}.month-label strong{display:block;font-weight:800}.month-label small{display:block;color:var(--toss-muted)}.pass-badge{border:1px solid rgba(2,147,89,.2);border-radius:999px;background:#E9FFF6;color:var(--toss-success);padding:6px 9px;font-size:.72rem;font-weight:800}.draft-field{border:1px solid var(--toss-border);border-radius:16px;background:var(--toss-bg-muted);padding:13px 14px;margin-top:14px}.draft-field label{display:flex;justify-content:space-between;margin:0 0 8px;color:var(--toss-muted);font-size:.78rem;font-weight:800}.draft-title{font-weight:800}.draft-body{min-height:112px;white-space:pre-wrap;color:var(--toss-text-secondary)}.draft-evidence{display:block;margin-top:10px;overflow-wrap:anywhere;color:var(--toss-muted);font-size:.78rem}.draft-actions{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-top:14px}.draft-actions button{min-height:44px;border-color:var(--toss-border);background:var(--toss-bg-muted);color:var(--toss-text-secondary);font-size:.86rem;padding:12px}.draft-actions button:last-child{background:var(--toss-blue);color:#FFFFFF}.calendar-toast{position:sticky;bottom:18px;margin:16px auto 0;width:max-content;max-width:100%;border-radius:999px;background:var(--toss-text);color:#FFFFFF;padding:11px 18px;font-weight:800;box-shadow:var(--toss-shadow-float)}.month-selector{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:8px;margin:18px 0 24px}.month-selector button{min-height:46px;border:1px solid var(--toss-border);border-radius:999px;background:#FFFFFF;color:var(--toss-text-secondary);box-shadow:none;font-size:.9rem;padding:12px 8px}.month-selector button[aria-pressed="true"]{border-color:var(--toss-blue);background:var(--toss-blue);color:#FFFFFF}.smartplace-composer{width:min(100%,720px);margin:14px auto 28px;border:1px solid var(--toss-border);border-radius:var(--toss-radius-card);background:#FFFFFF;box-shadow:var(--toss-shadow-float);overflow:hidden}.composer-tabs{display:flex;gap:8px;flex-wrap:wrap;padding:20px;border-bottom:1px solid var(--toss-border);background:var(--toss-bg-muted)}.composer-tabs button{min-height:40px;border:1px solid var(--toss-border);border-radius:999px;background:#FFFFFF;color:var(--toss-text-secondary);box-shadow:none;font-size:.88rem;padding:10px 14px}.composer-tabs button[aria-pressed="true"]{border-color:var(--toss-blue);background:var(--toss-blue);color:#FFFFFF}.composer-content{padding:24px}.media-dropzone{display:grid;place-items:center;gap:6px;min-height:172px;border:1px dashed #90C2FF;border-radius:22px;background:linear-gradient(180deg,#FFFFFF,var(--toss-blue-soft));color:var(--toss-muted);text-align:center;cursor:pointer}.media-dropzone .camera{font-size:1.9rem;color:var(--toss-blue)}.media-format{margin:12px 0 10px;color:var(--toss-muted);font-size:.9rem}.media-preview{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px}.media-thumb{display:flex;align-items:center;gap:8px;border:1px solid var(--toss-border);border-radius:16px;background:#FFFFFF;padding:8px 10px;font-size:.82rem}.media-thumb img{width:52px;height:52px;object-fit:cover;border-radius:14px}.composer-field{border-bottom:1px solid var(--toss-border);padding:18px 0}.composer-field label{display:flex;gap:8px;align-items:center;margin:0 0 8px;color:var(--toss-muted);font-weight:800}.composer-field input,.composer-field textarea{border:0;background:#FFFFFF;border-radius:0;padding:8px 0;font-weight:700}.composer-field textarea{min-height:118px}.composer-counter{text-align:right;color:var(--toss-subtle);font-family:var(--toss-font-family-code);font-size:.76rem;font-weight:800}.composer-toggle{display:flex;justify-content:space-between;align-items:center;width:100%;min-height:72px;border-radius:0;background:#FFFFFF;color:var(--toss-text);box-shadow:none;border-top:1px solid var(--toss-border);font-size:1rem;text-align:left}.composer-toggle:hover{background:var(--toss-bg-muted)}.switch{display:inline-block;width:42px;height:24px;border-radius:999px;background:#D1D6DB;position:relative}.switch::after{content:"";position:absolute;top:3px;left:3px;width:18px;height:18px;border-radius:50%;background:#FFFFFF;box-shadow:0 2px 6px rgba(0,27,55,.18);transition:left .2s var(--toss-ease)}.switch.on{background:var(--toss-blue)}.switch.on::after{left:21px}.composer-note{margin:0;padding:12px 22px;color:var(--toss-muted);font-size:.86rem;background:var(--toss-bg-muted)}.modal-backdrop{position:fixed;inset:0;z-index:50;display:grid;place-items:center;background:rgba(25,31,40,.58);backdrop-filter:blur(8px);padding:28px}.modal{width:min(100%,690px);max-height:min(92vh,900px);overflow:auto;border-radius:var(--toss-radius-module);background:var(--toss-bg);box-shadow:var(--toss-shadow-float)}.modal-header{display:flex;justify-content:space-between;gap:16px;align-items:center;background:var(--toss-text);color:#FFFFFF;padding:18px 22px}.modal-header small{display:block;color:#90C2FF;font-weight:800}.modal-header h2{margin:2px 0 0;font-size:1.2rem;font-weight:800}.modal-close{display:grid;place-items:center;width:40px;height:40px;border-radius:14px;background:rgba(255,255,255,.12);color:#FFFFFF;box-shadow:none;padding:0}.modal-body{padding:22px}.naver-preview{width:min(100%,460px);margin:0 auto;background:#FFFFFF;border:1px solid var(--toss-border);border-radius:22px;padding:18px;box-shadow:var(--toss-shadow-card)}.category-tabs{display:flex;gap:10px;align-items:center;margin-bottom:14px;font-size:.76rem;font-weight:800}.category-tabs span{padding:7px 10px;border:1px solid var(--toss-border);border-radius:999px}.category-tabs .selected{background:var(--toss-blue);color:#FFFFFF;border-color:var(--toss-blue)}.modal-row{display:grid;grid-template-columns:28px 1fr auto;gap:10px;align-items:start;border-top:1px solid var(--toss-border);padding:14px 0}.modal-row p{margin:0;white-space:pre-wrap}.toggle-row{display:flex;justify-content:space-between;align-items:center;border-top:1px solid var(--toss-border);padding:14px 0;color:var(--toss-text-secondary);font-weight:700}.segment{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;border-radius:16px;background:var(--toss-bg-muted);padding:6px;margin:12px 0}.segment span{padding:9px 8px;text-align:center;border-radius:12px;color:var(--toss-muted);font-weight:800}.segment .selected{background:#FFFFFF;color:var(--toss-blue);box-shadow:var(--toss-shadow-card)}.modal-evidence{border-radius:16px;background:var(--toss-blue-soft);color:var(--toss-blue-active);padding:12px;margin:12px 0;font-size:.88rem;font-weight:700}.modal-register{width:100%;background:#D1D6DB;color:#8B95A1}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}.preview-card small{display:block;overflow-wrap:anywhere}.preview-card ul{margin:8px 0 0;padding-left:18px}.preview-card li{overflow-wrap:anywhere}[hidden]{display:none!important}@keyframes fadeInUp{to{opacity:1;transform:translateY(0)}}.topbar,.hero>div,.progress li,.card,.side-card{opacity:0;transform:translateY(18px);animation:fadeInUp .55s var(--toss-ease) forwards}.topbar{animation-delay:.04s}.hero>div:first-child{animation-delay:.1s}.stats{animation-delay:.16s}.progress li:nth-child(1){animation-delay:.22s}.progress li:nth-child(2){animation-delay:.28s}.progress li:nth-child(3){animation-delay:.34s}.card{animation-delay:.38s}.side-card:nth-child(1){animation-delay:.44s}.side-card:nth-child(2){animation-delay:.5s}.side-card:nth-child(3){animation-delay:.56s}@media(max-width:1264px){main{width:min(100% - 32px,1120px)}.hero h1{font-size:clamp(2.8rem,7vw,4.7rem)}.month-selector{grid-template-columns:repeat(6,minmax(0,1fr))}}@media(max-width:940px){.hero{grid-template-columns:1fr;padding:64px 0 42px}.workspace{grid-template-columns:1fr}.identity-grid,.material-list,.month-grid,.sidebar{grid-template-columns:1fr}.voice-grid,.url-row{grid-template-columns:1fr}.calendar-head{grid-template-columns:1fr}.stats{grid-template-columns:repeat(3,1fr)}.stat{grid-template-columns:1fr;text-align:center;border-bottom:0;border-right:1px solid var(--toss-border)}.stat:last-child{border-right:0}}@media(max-width:640px){main{width:min(100% - 24px,1180px);margin-bottom:48px}.topbar{height:auto;align-items:flex-start;flex-direction:column;padding:14px 16px}.hero{display:block;padding:52px 0 38px}.hero h1{font-size:clamp(2.45rem,14vw,3.65rem)}.stats,.progress{grid-template-columns:1fr}.stat{grid-template-columns:70px 1fr;text-align:left;border-right:0;border-bottom:1px solid var(--toss-border)}.card{padding:22px}.month-selector{grid-template-columns:repeat(3,minmax(0,1fr))}.draft-actions{grid-template-columns:1fr}.actions button,.url-row button{width:100%}.smartplace-composer{width:100%}}@media(prefers-reduced-motion: reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important;animation:none!important}.topbar,.hero>div,.progress li,.card,.side-card{opacity:1!important;transform:none!important}}
</style>
<style id="toss-v2-structural">
.subscription-setup{margin:24px 0;padding:28px;border:1px solid #C9E2FF;border-radius:28px;background:linear-gradient(135deg,#FFFFFF,#E8F3FF);box-shadow:var(--toss-shadow-card)}.subscription-setup-head{display:flex;align-items:flex-start;justify-content:space-between;gap:20px}.subscription-setup h2{margin:5px 0 8px;font-size:1.8rem;letter-spacing:-.04em}.subscription-setup p{margin:0;color:var(--toss-muted)}.subscription-setup-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin-top:20px}.subscription-provider-card{display:grid;grid-template-columns:1fr auto;gap:16px;align-items:center;padding:18px;border:1px solid var(--toss-border);border-radius:20px;background:#FFFFFF}.subscription-provider-card h3{margin:0 0 4px}.subscription-provider-status{display:inline-flex;align-items:center;min-height:28px;margin-top:9px;padding:5px 10px;border-radius:999px;background:var(--toss-bg-muted);color:var(--toss-text-secondary);font-size:.82rem;font-weight:800}.subscription-provider-status[data-status="READY"]{background:#E9FFF6;color:var(--toss-success)}.subscription-provider-status[data-status="LOGIN_REQUIRED"]{background:#FFF3D6;color:var(--toss-warning)}.subscription-provider-status[data-status="UNAVAILABLE"]{background:#FFF0F1;color:var(--toss-danger)}.subscription-provider-card button{min-height:44px;padding:11px 15px;font-size:.88rem}.setup-message{min-height:24px;margin-top:14px!important;font-weight:700}.setup-privacy{margin-top:12px!important;font-size:.88rem}.setup-refresh{white-space:nowrap;background:#FFFFFF;color:var(--toss-blue);border-color:#C9E2FF}@media(max-width:760px){.subscription-setup-head{display:grid}.subscription-setup-grid{grid-template-columns:1fr}.subscription-provider-card{grid-template-columns:1fr}.setup-refresh{width:100%}}
.ai-material-panel{margin-top:20px;padding:24px;border:1px solid var(--toss-border);border-radius:24px;background:var(--toss-bg)}.ai-material-panel h3,.ai-material-panel h4{margin:0;color:var(--toss-text)}.generation-choice,.ai-provider-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:16px}.generation-choice button,.ai-provider-grid button{min-height:84px;border:1px solid var(--toss-border);background:#FFFFFF;color:var(--toss-text-secondary);text-align:left}.generation-choice button strong,.ai-provider-grid button strong{display:block;color:inherit;font-size:1rem}.generation-choice button small,.ai-provider-grid button small{display:block;margin-top:7px;color:var(--toss-muted);font-weight:600;line-height:1.4}.generation-choice button[aria-pressed="true"],.ai-provider-grid button[aria-pressed="true"]{border-color:var(--toss-blue);background:var(--toss-blue-soft);color:var(--toss-blue)}.ai-provider-grid button[data-status="LOGIN_REQUIRED"]{border-style:dashed}.ai-provider-grid button[data-status="UNAVAILABLE"]{opacity:.62}.ai-controls{margin-top:18px;padding-top:18px;border-top:1px solid var(--toss-border)}.ai-provider-status{margin:12px 0;color:var(--toss-muted);font-weight:700}.ai-action-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:10px;align-items:end;margin-top:14px}.ai-action-row label{display:grid;gap:6px;color:var(--toss-muted);font-size:.9rem;font-weight:700}.ai-question-form{margin-top:18px;padding:18px;border:1px solid #C9E2FF;border-radius:20px;background:#FFFFFF}.ai-question-list{display:grid;gap:12px;margin:14px 0}.ai-question-item{display:grid;gap:6px}.ai-question-item label{color:var(--toss-text);font-weight:800}.ai-question-item small{color:var(--toss-muted)}.ai-regenerate-month{width:100%;min-height:40px;margin-top:14px;padding:10px 12px;border-color:#C9E2FF;background:var(--toss-blue-soft);color:var(--toss-blue);font-size:.84rem}.ai-regenerate-month:hover{background:#D8EAFF}.ai-preview-note{margin:16px 0 0;color:var(--toss-muted);font-size:.86rem}.ai-material-panel .error{margin-top:10px}.ai-material-panel .loading{margin-top:10px}.ai-question-form button{width:100%}@media(max-width:760px){.generation-choice,.ai-provider-grid,.ai-action-row{grid-template-columns:1fr}.ai-action-row button{width:100%}}
body{background:#F2F4F6}body::before,body::after{background:none}.toss-app-frame{width:min(100% - 28px,1440px);margin:14px auto 56px;padding:0 24px 44px;border:1px solid var(--toss-border);border-radius:36px;background:#FFFFFF;box-shadow:0 20px 60px rgba(0,27,55,.1)}main{width:min(100%,1240px);margin:0 auto}.toss-shell::before{display:none}.topbar{position:relative;z-index:20;margin:0 -8px;padding:16px 20px;border-radius:22px;background:rgba(255,255,255,.94)}.toss-ui-badge{display:inline-flex;align-items:center;min-height:34px;padding:8px 12px;border-radius:999px;background:var(--toss-text);color:#FFFFFF;font-size:.72rem;font-weight:800;letter-spacing:.02em}.hero.toss-hero-flow{position:relative;grid-template-columns:minmax(0,1.05fr) minmax(380px,.95fr);gap:56px;min-height:690px;margin:24px 0 0;padding:72px 60px;border:1px solid var(--toss-border);border-radius:36px;background:#FFFFFF;overflow:hidden}.hero.toss-hero-flow::before{content:"";position:absolute;left:-120px;bottom:-180px;width:420px;height:420px;border-radius:50%;background:var(--toss-blue-soft)}.toss-hero-copy{position:relative;z-index:2;align-self:center}.toss-hero-copy h1{max-width:10.5ch;margin-top:18px;font-size:clamp(3.8rem,6.4vw,6.2rem);line-height:.98;letter-spacing:-.06em;word-break:keep-all}.toss-hero-copy p{max-width:540px;font-size:1.08rem}.toss-trust-row{display:flex;flex-wrap:wrap;gap:9px;margin-top:30px}.toss-trust-row span{display:inline-flex;align-items:center;min-height:38px;padding:9px 13px;border:1px solid var(--toss-border);border-radius:999px;background:#FFFFFF;color:var(--toss-text-secondary);font-size:.84rem;font-weight:700;box-shadow:0 6px 18px rgba(0,27,55,.05)}.toss-trust-row span::before{content:"✓";margin-right:6px;color:var(--toss-blue);font-weight:900}.toss-hero-visual{position:relative;display:grid;place-items:center;min-height:520px;border-radius:40px;background:linear-gradient(160deg,#E8F3FF 0%,#F9FAFB 66%,#FFFFFF 100%);overflow:hidden}.toss-hero-visual::before{content:"";position:absolute;width:390px;height:390px;border-radius:50%;background:var(--toss-blue);box-shadow:0 38px 80px rgba(49,130,246,.3)}.toss-hero-visual::after{content:"";position:absolute;right:-70px;bottom:-80px;width:240px;height:240px;border:36px solid rgba(49,130,246,.12);border-radius:50%}.toss-hero-visual .stats{z-index:2;width:min(82%,380px);transform:rotate(-2.5deg);border:0;border-radius:30px;box-shadow:0 32px 72px rgba(0,27,55,.24)}.toss-hero-visual .stat{min-height:112px}.toss-hero-visual .stat b{border-radius:18px}.toss-orbit-badge{position:absolute;z-index:3;right:20px;top:52px;display:grid;place-items:center;width:116px;height:116px;border:8px solid rgba(255,255,255,.75);border-radius:50%;background:#FFFFFF;color:var(--toss-text);box-shadow:0 20px 40px rgba(0,27,55,.18);transform:rotate(8deg)}.toss-orbit-badge strong{font-size:2.4rem;line-height:1;font-family:var(--toss-font-family-code)}.toss-orbit-badge span{color:var(--toss-blue);font-size:.66rem;font-weight:900;letter-spacing:.12em}.toss-step-dock{position:relative;z-index:5;width:min(90%,1030px);margin:-46px auto 42px;padding:13px;border:1px solid var(--toss-border);border-radius:28px;background:rgba(255,255,255,.96);box-shadow:0 24px 54px rgba(0,27,55,.13)}.toss-step-dock .progress{margin:0}.toss-step-dock .progress li{border:0;box-shadow:none;background:transparent}.toss-step-dock .progress .active{background:var(--toss-blue-soft)}.workspace{margin-top:0}.primary-flow>.card{border-radius:30px}.sidebar{margin-top:6px}.side-card.dark{background:linear-gradient(155deg,#191F28,#333D4B)}@media(max-width:900px){.toss-app-frame{width:min(100% - 16px,1440px);margin:8px auto 28px;padding:0 12px 24px;border-radius:26px}.topbar{top:0;margin:0;padding:14px 10px}.toss-ui-badge{display:none}.hero.toss-hero-flow{grid-template-columns:1fr;gap:28px;min-height:auto;padding:50px 28px}.toss-hero-copy h1{font-size:clamp(3rem,14vw,5rem)}.toss-hero-visual{min-height:440px}.toss-step-dock{width:94%;margin:-32px auto 30px}.toss-step-dock .progress{grid-template-columns:1fr}.toss-step-dock .progress li:not(.active){display:none}.generation-choice,.ai-provider-grid,.ai-action-row{grid-template-columns:1fr}}
</style>
</head>
<body data-design-version="toss-v2"><div class="toss-app-frame"><main class="toss-shell">
<!-- insane-design: toss (2026-07-30) -->
<!-- BOLD Direction: Friendly Fintech -->
<header class="topbar toss-navigation"><div class="brand"><div class="logo">N</div><div><span class="eyebrow">NAVER PLACE DRAFT WORKSPACE</span><span class="brand-title">월간 새소식 스튜디오</span></div></div><span class="toss-ui-badge">TOSS UI · FRIENDLY FINTECH</span><div class="pill">● 초안 전용 · 승인·예약·게시하지 않습니다</div></header>
<section class="hero toss-hero-flow"><div class="toss-hero-copy"><small>사업장을 3단계 자동화</small><h1>주소 하나로 매장다운<br>한 달 한 편을 준비합니다.</h1><p>네이버 플레이스의 공개 정보를 읽고, 매장의 실제 메뉴와 고객이 남긴 키워드를 근거로 새소식 초안의 정체성을 먼저 정리합니다. 확인되지 않은 할인과 이벤트는 쓰지 않습니다.</p><div class="toss-trust-row" aria-label="안전 범위"><span>공개 정보만 사용</span><span>12개월 초안 준비</span><span>발행 전 사람 확인</span></div></div><div class="toss-hero-visual"><div class="stats" aria-label="작업 상태"><div class="stat"><b>0</b><span>로그인 정보 저장</span></div><div class="stat"><b>12</b><span>월별 초안 목표</span></div><div class="stat"><b>3</b><span>사실·말투 QA</span></div></div><div class="toss-orbit-badge" aria-hidden="true"><strong>12</strong><span>MONTHS</span></div></div></section>
<section id="ai-setup-panel" class="subscription-setup" aria-labelledby="ai-setup-title"><div class="subscription-setup-head"><div><span class="section-kicker">AI 구독 연결</span><h2 id="ai-setup-title">각자의 AI 구독을 이 컴퓨터에서 사용합니다</h2><p id="ai-setup-summary" role="status" aria-live="polite">Codex와 Claude 상태를 확인하는 중입니다.</p></div><button id="setup-refresh-status" class="setup-refresh" type="button">상태 다시 확인</button></div><div class="subscription-setup-grid"><article class="subscription-provider-card"><div><h3>Codex</h3><p>ChatGPT 계정으로 Codex CLI에 직접 로그인합니다.</p><span id="setup-codex-status" class="subscription-provider-status" data-status="UNAVAILABLE">확인 중</span></div><button id="setup-codex-action" type="button" disabled>상태 확인 중</button></article><article class="subscription-provider-card"><div><h3>Claude</h3><p>Claude 계정으로 Claude CLI에 직접 로그인합니다.</p><span id="setup-claude-status" class="subscription-provider-status" data-status="UNAVAILABLE">확인 중</span></div><button id="setup-claude-action" type="button" disabled>상태 확인 중</button></article></div><p id="setup-message" class="setup-message" role="status" aria-live="polite"></p><p class="setup-privacy">로그인 정보는 이 앱에 저장하지 않습니다. 사용할 AI가 보이지 않으면 공식 CLI 설치가 필요합니다. Codex나 Claude 중 하나만 준비돼도 AI 소재를 만들 수 있습니다.</p></section>
<section class="toss-step-dock" aria-label="작업 단계"><ol class="progress" aria-label="진행 단계"><li class="active"><b>1</b><span>주소 넣기<br><small>네이버 URL 한 개</small></span></li><li><b>2</b><span>정체성 확인<br><small>사실과 말투 확인</small></span></li><li><b>3</b><span>12개월 초안<br><small>수동·승인·작성</small></span></li></ol></section>
<div class="workspace"><div class="primary-flow">
<section class="card" aria-labelledby="research-title"><span class="section-kicker">STEP 1</span><h2 id="research-title">네이버 플레이스 주소를 붙여넣어 주세요</h2><p class="helper">공개 확인용 정보만 읽습니다. 로그인하거나 새소식을 등록하지 않습니다. 매번 HAR 파일을 첨부하지 않습니다.</p><form id="research-form"><label class="sr-only" for="place_url">네이버 플레이스 URL</label><div class="url-row"><div class="input-shell"><span>⌕</span><input id="place_url" name="place_url" type="url" required autocomplete="url" placeholder="https://map.naver.com/p/entry/place/1234567890"></div><button id="research-button" type="submit">매장정보 조사</button></div><p id="research-error" class="error" role="alert" aria-live="assertive"></p><p id="research-loading" class="loading" role="status" hidden>매장 정보를 확인하는 중입니다…</p></form><p class="notice">현재 공식 자동 수집이 확인된 범위에서만 동작합니다. 로그인·쿠키·세션은 쓰지 않습니다.</p></section>
<section id="identity-section" class="card" aria-labelledby="identity-title" hidden><span class="section-kicker">STEP 2</span><h2 id="identity-title" tabindex="-1">스마트플레이스 미리보기</h2><p id="identity-source-note" class="helper">매장 정보와 고객 키워드를 검토한 뒤 12개월 초안의 방향을 정합니다. 초안은 네이버에 발행하지 않음 상태로만 확인합니다.</p><form id="identity-form"><div class="store-card"><div class="store-meta"><span id="store-category-pill" class="tag">업종 확인 전</span><h3 id="store-name">상호명 확인 전</h3><p id="store-address">주소 확인 전</p><div class="review-line"><span>방문자리뷰 <b id="visitor-review-count">-</b></span><span>블로그리뷰 <b id="blog-review-count">-</b></span></div></div></div><input id="identity_name" type="hidden"><input id="identity_category" type="hidden"><textarea id="identity_offerings" hidden></textarea><input id="identity_keywords" type="hidden"><div class="analysis-card" style="margin-top:18px"><h3><span>01 한 줄 정체성</span><small id="one-line-char-count">0자</small></h3><div id="one-line-identity" class="one-line-box">주소를 조사하면 자동으로 채워집니다.</div></div><div class="identity-grid"><section class="analysis-card" aria-labelledby="representative-title"><h3 id="representative-title"><span>02 대표 항목</span></h3><div id="representative-items" class="chips"></div></section><section class="analysis-card" aria-labelledby="evidence-title"><h3 id="evidence-title"><span>03 고객이 남긴 증거</span></h3><div id="customer-evidence" class="evidence-list"></div></section><section class="analysis-card" aria-labelledby="visit-title"><h3 id="visit-title"><span>04 편의·방문 상황</span></h3><div id="visit-context" class="chips"></div></section><section class="analysis-card" aria-labelledby="source-title"><h3 id="source-title"><span>05 확인이 필요한 추론</span></h3><ul id="source-claims"></ul></section></div><section class="analysis-card" aria-labelledby="news-material-title" style="margin-top:18px"><h3 id="news-material-title"><span>06 12개월 새소식 소재</span></h3><div id="news-material-cards" class="material-list"></div></section><section id="ai-material-panel" class="ai-material-panel" aria-labelledby="ai-material-title"><span class="section-kicker">GENERATION MODE</span><h3 id="ai-material-title">12개월 소재를 어떤 방식으로 만들까요?</h3><div class="generation-choice" role="group" aria-label="소재 생성 방식"><button id="generation-mode-template" type="button" aria-pressed="true"><strong>기존 방식</strong><small>검증된 규칙과 월별 템플릿으로 빠르게 만듭니다.</small></button><button id="generation-mode-ai" type="button" aria-pressed="false"><strong>구독 AI</strong><small>매장 특징을 먼저 기획한 뒤 월별 문안을 작성합니다.</small></button></div><div id="ai-controls" class="ai-controls" hidden><h4>사용할 구독 AI를 직접 선택해 주세요</h4><div class="ai-provider-grid" role="group" aria-label="구독 AI 선택"><button id="ai-provider-codex" type="button" data-provider="codex" data-status="UNAVAILABLE" aria-pressed="true"><strong>Codex</strong><small>상태 확인 전</small></button><button id="ai-provider-claude" type="button" data-provider="claude" data-status="UNAVAILABLE" aria-pressed="false"><strong>Claude</strong><small>상태 확인 전</small></button></div><p id="ai-provider-status" class="ai-provider-status" role="status">AI 상태를 확인해 주세요.</p><div class="ai-action-row"><label for="ai-regenerate-direction">월별 재생성 요청 <input id="ai-regenerate-direction" maxlength="500" placeholder="선택 사항 · 예: 예약보다 대표 메뉴를 강조해 주세요"></label><button id="ai-generate-button" type="button" disabled>선택한 AI로 12개월 만들기</button></div><p id="ai-loading" class="loading" role="status" hidden>선택한 AI가 매장별 소재를 기획하고 있습니다…</p><p id="ai-error" class="error" role="alert" aria-live="assertive"></p><section id="ai-question-form" class="ai-question-form" aria-labelledby="ai-question-title" hidden><h4 id="ai-question-title">매장 고유 정보를 조금만 더 알려주세요</h4><p class="helper">AI가 정보가 부족하다고 판단한 경우에만 최대 3개 질문을 보여줍니다.</p><div id="ai-question-list" class="ai-question-list"></div><button id="ai-question-submit" type="button">답변하고 계속 만들기</button></section><p class="ai-preview-note"><strong>PREVIEW_ONLY</strong> · 선택하지 않은 AI로 자동 전환하지 않으며, AI를 자동으로 바꾸지 않습니다. 로그인·브라우저·게시 권한은 제공하지 않습니다.</p></div></section><section class="voice-panel" aria-labelledby="voice-title"><span class="section-kicker">VOICE</span><h3 id="voice-title">이 매장은 어떤 말투로 이야기할까요?</h3><div class="voice-grid"><div><label for="owner_voice">사장님 말투</label><select id="owner_voice"><option>친근한 매장 소식형</option><option>차분한 전문가형</option><option>활기찬 이벤트형</option><option>담백한 안내형</option></select></div><div><label for="publish_year">발행 연도</label><input id="publish_year" inputmode="numeric" value="2026"></div></div><label for="identity_tone">정체성을 나타내는 말투</label><input id="identity_tone" required placeholder="예: 담백하고 친근하게"><label for="monthly_forbidden_terms">추가로 쓰지 않을 표현</label><textarea id="monthly_forbidden_terms" placeholder="쉼표로 구분 · 예: 최저가할인, 기적의, 무조건">최고, 무조건, 전문가가 인정한</textarea><p class="helper">각 월의 제목·본문·사진을 확인하고 필요한 부분만 수정합니다.</p><button id="calendar-button" class="voice-button" type="button" disabled>이 정체성으로 12개월 초안 만들기 ✨</button><p id="calendar-error" class="error" role="alert" aria-live="assertive"></p><p id="calendar-loading" class="loading" role="status" hidden>12개월 초안을 만드는 중입니다…</p></section></form></section>
<section id="calendar-section" class="card" aria-labelledby="calendar-title" hidden><div class="calendar-head"><div><span class="section-kicker">STEP 3</span><h2 id="calendar-title" tabindex="-1">12개월 초안 작성 <span class="scope">PREVIEW_ONLY</span></h2><p>월을 고르면 네이버 스마트플레이스 새소식 작성폼처럼 제목·본문·사진을 확인할 수 있습니다.</p></div><div class="calendar-stats"><span>PASS <b id="calendar-status-pass">0</b></span><span>수정 <b id="calendar-status-edited">0</b></span><span>보류 <b id="calendar-status-blocked">0</b></span></div></div><h3>월 선택</h3><div id="month-selector" class="month-selector" aria-label="월 선택"></div><section id="smartplace-composer" class="smartplace-composer" aria-labelledby="composer-heading" hidden><div id="composer-category-tabs" class="composer-tabs" role="tablist" aria-label="새소식 유형"><button type="button" data-category="알림" aria-pressed="true">알림</button><button type="button" data-category="임시휴무" aria-pressed="false">임시휴무</button><button type="button" data-category="EVENT" aria-pressed="false">EVENT</button><button type="button" data-category="SALE" aria-pressed="false">SALE</button><button type="button" data-category="NEW" aria-pressed="false">NEW</button></div><div class="composer-content"><h3 id="composer-heading" class="sr-only">새소식 작성폼</h3><label for="media-upload" class="media-dropzone"><span class="camera">📷</span><strong>사진·동영상을 올리고</strong><small>업로드 가능한 사진 및 동영상 파일 형식</small></label><input id="media-upload" type="file" accept="image/*,video/*" multiple hidden><p class="media-format">사진은 이 브라우저에서만 미리보기로 보관됩니다.</p><div id="media-preview" class="media-preview" aria-live="polite"></div><div class="composer-field"><label for="composer-title">제목 <span>5자 이상</span></label><input id="composer-title" maxlength="40" minlength="5" placeholder="제목을 입력하세요"><div id="composer-title-count" class="composer-counter">0자 / 40자</div></div><div class="composer-field"><label for="composer-body">상세 내용 <span>1000자</span></label><textarea id="composer-body" maxlength="1000" minlength="10" placeholder="고객에게 알리고 싶은 공지, 소식, 근황을 자유롭게 적어주세요."></textarea><div id="composer-body-count" class="composer-counter">0자 / 1000자</div></div></div><button id="composer-schedule-toggle" class="composer-toggle" type="button" aria-pressed="false"><span>일정을 설정할 수 있어요</span><span class="switch" aria-hidden="true"></span></button><button id="composer-notice-toggle" class="composer-toggle" type="button" aria-pressed="true"><span>공지로 등록하시겠어요?</span><span class="switch on" aria-hidden="true"></span></button><p class="composer-note">현재 화면은 초안 확인 전용입니다. 실제 예약·게시·공지 등록은 하지 않습니다.</p></section><div id="monthly-results" class="month-grid"></div><div id="calendar-toast" class="calendar-toast" role="status" aria-live="polite" hidden></div></section><div id="calendar-modal" class="modal-backdrop" hidden><div class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><div class="modal-header"><div><small>새소식 미리보기</small><h2 id="modal-title" tabindex="-1">월별 초안</h2></div><button id="modal-close" class="modal-close" type="button" aria-label="닫기">×</button></div><div class="modal-body"><div class="naver-preview"><div id="modal-category-tabs" class="category-tabs"><span class="selected">알림</span><span>EVENT</span><span>SALE</span><span>NEW</span></div><div class="modal-row"><span>📌</span><strong id="modal-title-text"></strong><small id="modal-title-count"></small></div><div class="modal-row"><span>📝</span><p id="modal-body-text"></p><small id="modal-body-count"></small></div><div class="toggle-row"><span>일정 설정</span><span class="switch" aria-hidden="true"></span></div><div class="toggle-row"><span>공지로 등록</span><span class="switch on" aria-hidden="true"></span></div><div class="segment"><span class="selected">초안</span><span>사람 확인</span><span>직접 등록</span></div><div id="modal-evidence" class="modal-evidence"></div><button id="modal-register-button" class="modal-register" type="button" disabled>등록</button><p class="helper" style="text-align:center">초안 전용 화면입니다. 네이버에 등록하지 않습니다.</p></div></div></div></div>
<aside class="sidebar" aria-label="보조 정보"><section class="side-card"><h3>저장할 예정 <span class="tag">2</span></h3><ul class="side-list"><li><span class="tag">●</span><span id="saved-store-name">URL을 조사하면 현재 매장이 표시됩니다.</span></li><li><span class="tag">●</span><span>월별 초안은 미리보기로만 보관됩니다.</span></li></ul></section><section class="side-card dark"><h3>글쓰기 원칙</h3><p><strong>사람처럼 쓰되,<br>사실 밖으로 나가지 않습니다.</strong></p><ol class="side-list"><li><b>1</b><span>실제 공개 근거만 사용</span></li><li><b>2</b><span>과장·확정 표현 차단</span></li><li><b>3</b><span>발행 전 사람 확인</span></li></ol></section><section class="side-card"><h3>스마트플레이스 규격</h3><ul class="side-list"><li>제목 5~40자</li><li>본문 10~1,000자</li><li>초안은 발행 전 사람 확인</li><li>초안은 PREVIEW_ONLY</li></ul></section></aside></div>
</main></div><script>
'use strict';
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];

let identityPreview=null, previewBusy=false, currentCalendar=null, currentComposerMonthIndex=-1;
let monthlyEditorState={}, currentNewsMaterialCards=[], templateNewsMaterialCards=[], aiNewsMaterialCards=[];
let selectedGenerationMode='template', selectedAiProvider='codex', aiProviderStatuses={};
let aiBusy=false, setupLoginBusy=false, aiGeneratedMaterials=false, aiQuestions=[], aiAnswers=[], pendingAiAction=null;
const reduceMotion=window.matchMedia('(prefers-reduced-motion: reduce)');

async function post(path,payload){const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});let data;try{data=await response.json()}catch{throw new Error('서버 응답을 확인할 수 없습니다.')}if(!response.ok){const error=new Error(data.error||'요청을 처리하지 못했습니다.');error.status=response.status;error.code=data.code||'';throw error}return data}
async function getJson(path){const response=await fetch(path,{headers:{'Cache-Control':'no-cache'}});let data;try{data=await response.json()}catch{throw new Error('서버 응답을 확인할 수 없습니다.')}if(!response.ok){const error=new Error(data.error||'요청을 처리하지 못했습니다.');error.status=response.status;error.code=data.code||'';throw error}return data}
function splitTerms(value){return [...new Set(value.split(/[,\n]/).map(item=>item.trim()).filter(Boolean))]}
function updateGenerationButtons(){const selectedStatus=aiProviderStatuses[selectedAiProvider]||'UNAVAILABLE';$('#calendar-button').disabled=previewBusy||!identityPreview||(selectedGenerationMode==='ai'&&!aiGeneratedMaterials);$('#calendar-button').textContent=selectedGenerationMode==='ai'?'AI 소재를 작성폼에 연결하기':'이 정체성으로 12개월 초안 만들기 ✨';$('#ai-generate-button').disabled=aiBusy||!identityPreview||selectedStatus!=='READY'}
function setPreviewBusy(kind,on){previewBusy=on;$('#research-button').disabled=on;$('#'+kind+'-loading').hidden=!on;updateGenerationButtons()}
const ownerEditableFields=['#identity_name','#identity_category','#identity_offerings'];
function formatCount(value){return Number.isInteger(value)&&value>=0?value.toLocaleString('ko-KR'):'확인 전'}
function setChips(container,items,emptyText){container.replaceChildren();const values=(items||[]).filter(Boolean);if(!values.length){const empty=document.createElement('span');empty.className='helper';empty.textContent=emptyText;container.append(empty);return}values.slice(0,20).forEach(value=>{const chip=document.createElement('span');chip.className='chip';chip.textContent=value;container.append(chip)})}
function resetIdentityPreview(){identityPreview=null;currentCalendar=null;currentComposerMonthIndex=-1;monthlyEditorState={};currentNewsMaterialCards=[];resetAiState();$('#identity-section').hidden=true;$('#calendar-section').hidden=true;$('#calendar-modal').hidden=true;$('#calendar-error').textContent='';ownerEditableFields.forEach(selector=>{const input=$(selector);input.value=''});$('#identity_keywords').value='';$('#identity_tone').value='';$('#owner_voice').value='친근한 매장 소식형';$('#store-name').textContent='상호명 확인 전';$('#store-address').textContent='주소 확인 전';$('#store-category-pill').textContent='업종 확인 전';$('#saved-store-name').textContent='URL을 조사하면 현재 매장이 표시됩니다.';$('#visitor-review-count').textContent='-';$('#blog-review-count').textContent='-';$('#one-line-identity').textContent='주소를 조사하면 자동으로 채워집니다.';$('#one-line-char-count').textContent='0자';$('#source-claims').replaceChildren();$('#news-material-cards').replaceChildren();setChips($('#representative-items'),[], '대표 항목 확인 전');$('#customer-evidence').replaceChildren();setChips($('#visit-context'),[], '편의 정보 확인 전');$('#monthly-results').replaceChildren();$('#month-selector').replaceChildren();$('#smartplace-composer').hidden=true;$('#media-upload').value='';$('#media-preview').replaceChildren();$('#composer-title').value='';$('#composer-body').value='';$('#composer-title-count').textContent='0자 / 40자';$('#composer-body-count').textContent='0자 / 1000자';$('#calendar-status-pass').textContent='0';$('#calendar-status-edited').textContent='0';$('#calendar-status-blocked').textContent='0';$('#calendar-toast').hidden=true;$('#calendar-toast').textContent='';$('#calendar-button').disabled=true}
function showPreviewSection(section,title){section.hidden=false;title.focus({preventScroll:true});section.scrollIntoView({behavior:reduceMotion.matches?'auto':'smooth',block:'start'})}
function populateIdentity(data){identityPreview=data;const ownerConfirmation=data.status==='OWNER_CONFIRMATION_REQUIRED'||data.status==='OWNER_FACTS_NEEDS_CONFIRMATION';const hasOwnerFacts=data.status==='OWNER_FACTS_NEEDS_CONFIRMATION';$('#identity_name').value=data.display_name||'';$('#identity_category').value=data.category||'';$('#identity_offerings').value=(data.offerings||[]).join('\n');$('#identity_keywords').value=(data.identity_keywords||[]).join(', ');$('#identity_tone').value=data.tone||'담백하고 친근하게';$('#store-name').textContent=data.display_name||'상호명 확인 필요';$('#store-address').textContent=data.address||'주소 확인 필요';$('#store-category-pill').textContent=data.category||'업종 확인 필요';$('#saved-store-name').textContent=(data.display_name||'현재 매장')+' · '+(data.category||'업종 확인 필요');$('#visitor-review-count').textContent=formatCount(data.visitor_review_count);$('#blog-review-count').textContent=formatCount(data.blog_review_count);if(data.status==='OWNER_CONFIRMATION_REQUIRED'){$('#identity-source-note').textContent='URL에서 자동 확인하지 못했습니다. 상호명·업종·대표 항목·말투를 확인한 뒤 다음 단계에서 12개월 초안을 연결합니다.'}else if(hasOwnerFacts){$('#identity-source-note').textContent='이 Place ID에 저장된 로컬 매장정보를 불러왔습니다. 현재 화면에서 말투와 금지 표현을 확인하세요.'}else{$('#identity-source-note').textContent='공개 정보와 등록된 템플릿 응답을 바탕으로 정체성을 정리했습니다. 발행 전에는 반드시 사람이 확인해야 합니다.'}if(!$('#publish_year').value){$('#publish_year').value=String(new Date().getFullYear())}}
function renderNewsMaterialCards(items){const list=$('#news-material-cards');list.replaceChildren();const values=(items||[]).filter(Boolean);currentNewsMaterialCards=values.slice(0,12).map((item,index)=>({month:Number(item.month)||index+1,title:item.title||'',body:item.body||'',month_label:item.month_label||String(index+1)+'월',evidence_ids:Array.isArray(item.evidence_ids)?item.evidence_ids:[]}));if(!values.length){const empty=document.createElement('p');empty.className='helper';empty.textContent='12개월 소재 확인 전';list.append(empty);return}currentNewsMaterialCards.forEach(item=>{const card=document.createElement('article');card.className='material-card';const month=document.createElement('span');month.className='tag';month.textContent=item.month_label||'월별 소재';const title=document.createElement('strong');title.textContent=item.title||'소재 제목 확인 필요';const body=document.createElement('p');body.textContent=item.body||'';card.append(month,title,body);if(aiGeneratedMaterials&&selectedGenerationMode==='ai'){const regenerate=document.createElement('button');regenerate.type='button';regenerate.className='ai-regenerate-month';regenerate.textContent=item.month+'월만 AI로 다시 만들기';regenerate.addEventListener('click',event=>{event.stopPropagation();requestAiMonthRegeneration(item.month)});card.append(regenerate)}list.append(card)})}
function renderMarketingBrief(brief,candidates){const oneLine=(brief&&brief.one_line_identity&&brief.one_line_identity.text)||((candidates||[])[0]&&(candidates||[])[0].text)||'알 수 없음';$('#one-line-identity').textContent=oneLine;$('#one-line-char-count').textContent=String(oneLine.length)+'자';let representative=(brief&&brief.representative_items&&brief.representative_items.items||[]).map(item=>item.name).filter(Boolean);if(!representative.length&&identityPreview){representative=(identityPreview.offerings&&identityPreview.offerings.length?identityPreview.offerings:[identityPreview.category]).filter(Boolean)}setChips($('#representative-items'),representative,'대표 항목 확인 전');const evidence=$('#customer-evidence');evidence.replaceChildren();const reviews=(brief&&brief.customer_evidence&&brief.customer_evidence.keyword_reviews)||[];const aggregateReviews=[['방문자리뷰',identityPreview&&identityPreview.visitor_review_count],['블로그리뷰',identityPreview&&identityPreview.blog_review_count]].filter(item=>Number.isInteger(item[1])&&item[1]>=0);const addEvidenceRow=(label,value)=>{const row=document.createElement('div');row.className='evidence-row';const name=document.createElement('span');name.textContent=label;const count=document.createElement('b');count.textContent=formatCount(value);row.append(name,count);evidence.append(row)};if(!reviews.length&&!aggregateReviews.length){const empty=document.createElement('p');empty.className='helper';empty.textContent='고객 키워드 확인 전';evidence.append(empty)}else{reviews.slice(0,8).forEach(review=>addEvidenceRow(review.keyword,review.count));aggregateReviews.forEach(item=>addEvidenceRow(item[0],item[1]))}const amenities=(brief&&brief.visit_context&&brief.visit_context.amenities)||[];setChips($('#visit-context'),amenities,'편의 정보 확인 전');const inferences=(brief&&brief.marketing_inferences_to_verify&&brief.marketing_inferences_to_verify.items)||[];const list=$('#source-claims');list.replaceChildren();inferences.slice(0,3).forEach(item=>{const li=document.createElement('li');li.textContent=item.text+' · '+item.reason;list.append(li)});templateNewsMaterialCards=(brief&&brief.news_material_cards&&brief.news_material_cards.items||[]).slice(0,12);renderNewsMaterialCards(templateNewsMaterialCards)}
function resetAiState(){selectedGenerationMode='template';selectedAiProvider='codex';aiBusy=false;aiGeneratedMaterials=false;aiQuestions=[];aiAnswers=[];pendingAiAction=null;templateNewsMaterialCards=[];aiNewsMaterialCards=[];$('#generation-mode-template').setAttribute('aria-pressed','true');$('#generation-mode-ai').setAttribute('aria-pressed','false');$('#ai-controls').hidden=true;$('#ai-provider-codex').setAttribute('aria-pressed','true');$('#ai-provider-claude').setAttribute('aria-pressed','false');$('#ai-provider-status').textContent='AI 상태를 확인해 주세요.';$('#ai-question-form').hidden=true;$('#ai-question-list').replaceChildren();$('#ai-error').textContent='';$('#ai-loading').hidden=true;$('#ai-regenerate-direction').value='';updateGenerationButtons()}
function setAiBusy(on){aiBusy=on;$('#ai-loading').hidden=!on;$$('#ai-provider-codex,#ai-provider-claude').forEach(button=>{button.disabled=on});updateGenerationButtons()}
function renderSetupProviderStatus(){const labels={READY:'사용 가능',LOGIN_REQUIRED:'로그인 필요',UNAVAILABLE:'설치 필요'};['codex','claude'].forEach(provider=>{const status=aiProviderStatuses[provider]||'UNAVAILABLE';const badge=$('#setup-'+provider+'-status');const action=$('#setup-'+provider+'-action');badge.dataset.status=status;badge.textContent=labels[status]||'상태 확인 필요';action.disabled=setupLoginBusy||status!=='LOGIN_REQUIRED';action.textContent=status==='READY'?'연결 완료':status==='LOGIN_REQUIRED'?'로그인 창 열기':'공식 CLI 설치 필요'});const ready=Object.values(aiProviderStatuses).filter(status=>status==='READY').length;$('#ai-setup-summary').textContent=ready?ready+'개의 AI 구독을 사용할 수 있습니다. 사용할 AI는 작성 단계에서 직접 선택합니다.':'사용 가능한 AI가 없습니다. 설치 또는 로그인을 확인해 주세요.'}
function renderAiProviderStatus(){renderSetupProviderStatus();const labels={READY:'사용 가능',LOGIN_REQUIRED:'로그인 필요',UNAVAILABLE:'사용 불가'};$$('#ai-provider-codex,#ai-provider-claude').forEach(button=>{const provider=button.dataset.provider;const status=aiProviderStatuses[provider]||'UNAVAILABLE';button.dataset.status=status;button.setAttribute('aria-pressed',provider===selectedAiProvider?'true':'false');const small=button.querySelector('small');if(small)small.textContent=labels[status]||'상태 확인 필요'});const selectedStatus=aiProviderStatuses[selectedAiProvider]||'UNAVAILABLE';$('#ai-provider-status').textContent=selectedStatus==='READY'?(selectedAiProvider==='codex'?'Codex 구독 로그인이 준비됐습니다.':'Claude 구독 로그인이 준비됐습니다.'):selectedStatus==='LOGIN_REQUIRED'?'선택한 AI에 먼저 직접 로그인해 주세요. 다른 AI로 자동 전환하지 않습니다.':'선택한 AI 실행파일을 사용할 수 없습니다.';updateGenerationButtons()}
async function loadAiProviders(){try{const data=await getJson('/api/ai/providers');aiProviderStatuses=Object.fromEntries((data.providers||[]).map(item=>[item.provider,item.status]));$('#ai-error').textContent=''}catch(error){aiProviderStatuses={codex:'UNAVAILABLE',claude:'UNAVAILABLE'};$('#ai-error').textContent=error.message}renderAiProviderStatus()}
async function startProviderLogin(provider){if(setupLoginBusy||!['codex','claude'].includes(provider)||aiProviderStatuses[provider]!=='LOGIN_REQUIRED')return;setupLoginBusy=true;$('#setup-message').textContent=(provider==='codex'?'Codex':'Claude')+' 공식 로그인 창을 여는 중입니다. 로그인은 해당 창에서 직접 완료해 주세요.';renderSetupProviderStatus();try{await post('/api/ai/providers/login',{provider});$('#setup-message').textContent='로그인 창을 열었습니다. 완료한 뒤 상태 다시 확인을 눌러 주세요.';window.setTimeout(loadAiProviders,2000)}catch(error){$('#setup-message').textContent=error.message}finally{setupLoginBusy=false;renderSetupProviderStatus()}}
async function setGenerationMode(mode){selectedGenerationMode=mode==='ai'?'ai':'template';$('#generation-mode-template').setAttribute('aria-pressed',selectedGenerationMode==='template'?'true':'false');$('#generation-mode-ai').setAttribute('aria-pressed',selectedGenerationMode==='ai'?'true':'false');$('#ai-controls').hidden=selectedGenerationMode!=='ai';if(selectedGenerationMode==='template'){aiGeneratedMaterials=false;renderNewsMaterialCards(templateNewsMaterialCards)}else{aiGeneratedMaterials=aiNewsMaterialCards.length===12;renderNewsMaterialCards(aiGeneratedMaterials?aiNewsMaterialCards:templateNewsMaterialCards);await loadAiProviders()}updateGenerationButtons()}
function selectAiProvider(provider){if(!['codex','claude'].includes(provider)||aiBusy)return;selectedAiProvider=provider;aiGeneratedMaterials=false;aiNewsMaterialCards=[];aiQuestions=[];aiAnswers=[];pendingAiAction=null;$('#ai-question-form').hidden=true;$('#ai-question-list').replaceChildren();$('#ai-error').textContent='';renderNewsMaterialCards(templateNewsMaterialCards);renderAiProviderStatus()}
function renderAiQuestions(questions){const remaining=Math.max(0,3-aiAnswers.length);const bounded=questions.slice(0,3).slice(0,remaining);aiQuestions=bounded;const list=$('#ai-question-list');list.replaceChildren();bounded.forEach((item,index)=>{const wrapper=document.createElement('div');wrapper.className='ai-question-item';const label=document.createElement('label');const inputId='ai-question-'+index;label.htmlFor=inputId;label.textContent=item.question;const reason=document.createElement('small');reason.textContent=item.reason||'매장별 소재를 구분하는 데 필요한 정보입니다.';const textarea=document.createElement('textarea');textarea.id=inputId;textarea.dataset.questionId=item.question_id;textarea.maxLength=500;textarea.required=true;textarea.placeholder='사실대로 짧게 답해 주세요.';wrapper.append(label,reason,textarea);list.append(wrapper)});$('#ai-question-form').hidden=!bounded.length;if(bounded.length)$('#ai-question-title').focus({preventScroll:true})}
function collectAiAnswers(){const next=[...aiAnswers];$$('#ai-question-list textarea').forEach(input=>{const questionId=input.dataset.questionId||'';const answer=input.value.trim();if(!answer)throw new Error('추가 질문에 답해 주세요.');const existing=next.find(item=>item.question_id===questionId);if(existing)existing.answer=answer;else next.push({question_id:questionId,answer})});if(next.length>3)throw new Error('추가 문답은 최대 3개까지 가능합니다.');return next}
function applyAiMaterials(items,forceMonth=0){const values=(items||[]).slice(0,12);aiNewsMaterialCards=values;aiGeneratedMaterials=true;renderNewsMaterialCards(aiNewsMaterialCards);if(currentCalendar){values.forEach((item,index)=>{const state=getComposerState(index);if(!state.dirty||item.month===forceMonth){state.title=item.title||state.title;state.body=item.body||state.body;if(item.month===forceMonth)state.dirty=false}refreshMonthSummary(index)});if(currentComposerMonthIndex>=0)renderSmartplaceComposer()}updateGenerationButtons()}
function aiBasePayload(answers){return {provider:selectedAiProvider,identity:collectConfirmedIdentity(),answers,forbidden_terms:splitTerms($('#monthly_forbidden_terms').value)}}
async function runAiAction(action,answers){if(aiBusy||!identityPreview)return;pendingAiAction=action;$('#ai-error').textContent='';setAiBusy(true);try{let path='/api/ai/materials';let payload=aiBasePayload(answers);if(action.type==='regenerate'){path='/api/ai/materials/regenerate';payload={...payload,month:action.month,existing_materials:currentNewsMaterialCards.map(item=>({month:item.month,title:item.title,body:item.body})),user_direction:action.user_direction||''}}const data=await post(path,payload);aiAnswers=answers;if(data.status==='NEEDS_INPUT'){renderAiQuestions(data.questions||[]);return}$('#ai-question-form').hidden=true;$('#ai-question-list').replaceChildren();aiQuestions=[];pendingAiAction=null;if(action.type==='regenerate'){const updated=currentNewsMaterialCards.map(item=>item.month===action.month?data.material:item);applyAiMaterials(updated,action.month);$('#ai-provider-status').textContent=action.month+'월 소재를 '+selectedAiProvider+'로 다시 만들었습니다.'}else{applyAiMaterials(data.materials||[]);$('#ai-provider-status').textContent='12개월 소재를 '+selectedAiProvider+'로 만들었습니다. 아래 버튼으로 작성폼에 연결하세요.'}}catch(error){$('#ai-error').textContent=error.message}finally{setAiBusy(false)}}
function requestAiMaterialGeneration(){aiAnswers=[];aiQuestions=[];pendingAiAction={type:'generate'};runAiAction(pendingAiAction,[])}
function requestAiMonthRegeneration(month){if(currentNewsMaterialCards.length!==12){$('#ai-error').textContent='먼저 12개월 AI 소재를 만들어 주세요.';return}const action={type:'regenerate',month,user_direction:$('#ai-regenerate-direction').value.trim()};pendingAiAction=action;runAiAction(action,aiAnswers)}
function collectConfirmedIdentity(){const ownerVoice=$('#owner_voice').value.trim();const tone=$('#identity_tone').value.trim();const identityKeywords=Array.isArray(identityPreview.identity_keywords)?identityPreview.identity_keywords:splitTerms($('#identity_keywords').value);return {research_id:identityPreview.research_id,owner_facts_revision:identityPreview.owner_facts_revision??null,public_place_id:identityPreview.public_place_id??null,canonical_url:identityPreview.canonical_url||'',observed_at_utc:identityPreview.observed_at_utc||'',display_name:$('#identity_name').value.trim(),category:$('#identity_category').value.trim(),description:identityPreview.description||'',address:identityPreview.address||'',offerings:splitTerms($('#identity_offerings').value),source_claims:Array.isArray(identityPreview.source_claims)?identityPreview.source_claims:[],identity_keywords:identityKeywords,tone:[ownerVoice,tone].filter(Boolean).join(' · '),status:identityPreview.status||'',confirmed:true}}
function calendarPayload(identity){const year=$('#publish_year').value.trim();return {identity,start_month:year+'-01',forbidden_terms:splitTerms($('#monthly_forbidden_terms').value)}}
async function refreshIdentityForCalendar(){const ownerVoice=$('#owner_voice').value;const tone=$('#identity_tone').value;const data=await post('/api/research',{url:$('#place_url').value.trim()});populateIdentity(data.identity);renderMarketingBrief(data.marketing_brief,data.identity_candidates);if(ownerVoice)$('#owner_voice').value=ownerVoice;if(tone)$('#identity_tone').value=tone;return collectConfirmedIdentity()}
async function requestCalendarWithSnapshotRefresh(){const payload=calendarPayload(collectConfirmedIdentity());try{return await post('/api/calendar',payload)}catch(error){if(error.status===409&&error.code==='RESEARCH_SNAPSHOT_MISMATCH'){$('#calendar-error').textContent='조사 결과를 새로 확인하는 중입니다…';const identity=await refreshIdentityForCalendar();return await post('/api/calendar',calendarPayload(identity))}throw error}}
function primaryCandidate(month){return (month.candidates||[]).find(candidate=>candidate.style==='FRIENDLY')||(month.candidates||[])[0]}
function monthNumber(month){return Number(month.year_month.slice(5,7))}
function countText(value,max){return String((value||'').length)+' / '+max+'자'}
function copyDraft(candidate){const text=candidate.title+'\n\n'+candidate.body;if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(text).catch(()=>{})}}
function monthKey(index){return String(index)}
function composerCount(value,max){return String((value||'').length)+'자 / '+max+'자'}
function baseComposerState(month,index){const candidate=primaryCandidate(month)||{title:'',body:'',facts_used:[],operator_checks:[]};const material=currentNewsMaterialCards[index]||{};return {category:'알림',title:material.title||candidate.title||'',body:material.body||candidate.body||'',media:[],scheduled:false,notice:true,dirty:false}}
function getComposerState(index){const key=monthKey(index);if(!monthlyEditorState[key])monthlyEditorState[key]=baseComposerState(currentCalendar.months[index],index);return monthlyEditorState[key]}
function updateToggleButton(button,on){button.setAttribute('aria-pressed',on?'true':'false');const knob=button.querySelector('.switch');if(knob)knob.classList.toggle('on',on)}
function updateComposerCounts(){$('#composer-title-count').textContent=composerCount($('#composer-title').value,40);$('#composer-body-count').textContent=composerCount($('#composer-body').value,1000)}
function updateCalendarStats(){if(!currentCalendar)return;const edited=Object.values(monthlyEditorState).filter(state=>state&&state.dirty).length;$('#calendar-status-pass').textContent=String(currentCalendar.months.length);$('#calendar-status-edited').textContent=String(edited);$('#calendar-status-blocked').textContent='0'}
function saveCurrentComposerDraft(){if(!currentCalendar||currentComposerMonthIndex<0)return;const state=getComposerState(currentComposerMonthIndex);const selected=$('#composer-category-tabs button[aria-pressed="true"]');state.category=selected?selected.dataset.category||'알림':'알림';state.title=$('#composer-title').value;state.body=$('#composer-body').value;state.scheduled=$('#composer-schedule-toggle').getAttribute('aria-pressed')==='true';state.notice=$('#composer-notice-toggle').getAttribute('aria-pressed')==='true';updateComposerCounts();updateCalendarStats();refreshMonthSummary(currentComposerMonthIndex)}
function renderMediaPreview(files){const preview=$('#media-preview');preview.replaceChildren();const values=(files||[]).filter(Boolean);if(!values.length){const empty=document.createElement('span');empty.className='helper';empty.textContent='선택한 사진·동영상 없음';preview.append(empty);return}values.forEach(file=>{const item=document.createElement('div');item.className='media-thumb';if(file.dataUrl&&String(file.type||'').startsWith('image/')){const img=document.createElement('img');img.alt=file.name;img.src=file.dataUrl;item.append(img)}const name=document.createElement('span');name.textContent=file.name;item.append(name);preview.append(item)})}
function renderSmartplaceComposer(){if(!currentCalendar||currentComposerMonthIndex<0)return;const state=getComposerState(currentComposerMonthIndex);$('#smartplace-composer').hidden=false;$$('#composer-category-tabs button').forEach(button=>button.setAttribute('aria-pressed',(button.dataset.category===state.category)?'true':'false'));$('#composer-title').value=state.title;$('#composer-body').value=state.body;updateToggleButton($('#composer-schedule-toggle'),state.scheduled);updateToggleButton($('#composer-notice-toggle'),state.notice);renderMediaPreview(state.media);updateComposerCounts();refreshMonthButtons()}
function refreshMonthButtons(){$$('#month-selector button').forEach((button,index)=>button.setAttribute('aria-pressed',index===currentComposerMonthIndex?'true':'false'));$$('.draft-month-card').forEach((card,index)=>card.classList.toggle('selected',index===currentComposerMonthIndex))}
function refreshMonthSummary(index){if(!currentCalendar||index<0)return;const card=$$('.draft-month-card')[index];if(!card)return;const state=getComposerState(index);const title=card.querySelector('.draft-title');const body=card.querySelector('.draft-body');if(title)title.textContent=state.title;if(body)body.textContent=state.body}
function selectMonthDraft(index){if(!currentCalendar||!currentCalendar.months[index])return;if(currentComposerMonthIndex!==index)saveCurrentComposerDraft();currentComposerMonthIndex=index;renderSmartplaceComposer()}
function markComposerEdited(){if(!currentCalendar||currentComposerMonthIndex<0)return;getComposerState(currentComposerMonthIndex).dirty=true;saveCurrentComposerDraft()}
function setComposerCategory(value){if(!currentCalendar||currentComposerMonthIndex<0)return;const state=getComposerState(currentComposerMonthIndex);state.category=value;state.dirty=true;renderSmartplaceComposer();updateCalendarStats()}
function renderMonthlyCalendar(data){currentCalendar=data;monthlyEditorState={};currentComposerMonthIndex=-1;const results=$('#monthly-results');const selector=$('#month-selector');results.replaceChildren();selector.replaceChildren();$('#calendar-status-pass').textContent=String(data.months.length);$('#calendar-status-edited').textContent='0';$('#calendar-status-blocked').textContent='0';data.months.forEach((month,index)=>{const candidate=primaryCandidate(month);const initialState=getComposerState(index);const monthButton=document.createElement('button');monthButton.type='button';monthButton.textContent=monthNumber(month)+'월';monthButton.setAttribute('aria-pressed','false');monthButton.addEventListener('click',()=>selectMonthDraft(index));selector.append(monthButton);const card=document.createElement('article');card.className='draft-month-card';card.tabIndex=0;card.setAttribute('role','button');card.setAttribute('aria-label',monthNumber(month)+'월 초안 편집');const top=document.createElement('div');top.className='month-top';const indexBox=document.createElement('div');indexBox.className='month-index';const number=document.createElement('div');number.className='month-number';number.textContent=String(index+1);const label=document.createElement('div');label.className='month-label';const strong=document.createElement('strong');strong.textContent=monthNumber(month)+'월';const small=document.createElement('small');small.textContent=month.theme;label.append(strong,small);indexBox.append(number,label);const pass=document.createElement('span');pass.className='pass-badge';pass.textContent='PASS';top.append(indexBox,pass);const titleBox=document.createElement('div');titleBox.className='draft-field';const titleLabel=document.createElement('label');titleLabel.textContent='제목';const titleCount=document.createElement('small');titleCount.textContent=countText(initialState.title,40);titleLabel.append(titleCount);const title=document.createElement('div');title.className='draft-title';title.textContent=initialState.title;titleBox.append(titleLabel,title);const bodyBox=document.createElement('div');bodyBox.className='draft-field';const bodyLabel=document.createElement('label');bodyLabel.textContent='본문';const bodyCount=document.createElement('small');bodyCount.textContent=countText(initialState.body,1000);bodyLabel.append(bodyCount);const body=document.createElement('div');body.className='draft-body';body.textContent=initialState.body;bodyBox.append(bodyLabel,body);const actions=document.createElement('div');actions.className='draft-actions';[['편집',()=>selectMonthDraft(index)],['복사',()=>copyDraft(getComposerState(index))],['미리보기',()=>openCalendarModal(month)]].forEach(([labelText,handler])=>{const button=document.createElement('button');button.type='button';button.textContent=labelText;button.addEventListener('click',event=>{event.stopPropagation();handler()});actions.append(button)});card.addEventListener('click',()=>selectMonthDraft(index));card.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();selectMonthDraft(index)}});card.append(top,titleBox,bodyBox,actions);results.append(card)});if(data.months.length)selectMonthDraft(0);$('#calendar-toast').textContent='12개월 초안 생성 완료 · PASS '+data.months.length+'건';$('#calendar-toast').hidden=false}
function openCalendarModal(month){const index=currentCalendar?currentCalendar.months.indexOf(month):-1;const state=index>=0?getComposerState(index):null;const candidate=state||primaryCandidate(month);if(!candidate)return;$('#modal-title').textContent=monthNumber(month)+'월 초안';$('#modal-title-text').textContent=candidate.title;$('#modal-body-text').textContent=candidate.body;$('#modal-title-count').textContent=countText(candidate.title,40);$('#modal-body-count').textContent=countText(candidate.body,1000);$('#modal-evidence').textContent='초안 전용 미리보기입니다. 사진·제목·본문을 확인한 뒤 필요한 경우 직접 수정하세요.';$('#calendar-modal').hidden=false;$('#modal-close').focus({preventScroll:true})}
function closeCalendarModal(){$('#calendar-modal').hidden=true}
$$('#composer-category-tabs button').forEach(button=>button.addEventListener('click',()=>setComposerCategory(button.dataset.category||'알림')));
$('#composer-title').addEventListener('input',markComposerEdited);$('#composer-body').addEventListener('input',markComposerEdited);
$('#composer-schedule-toggle').addEventListener('click',()=>{if(!currentCalendar||currentComposerMonthIndex<0)return;const next=$('#composer-schedule-toggle').getAttribute('aria-pressed')!=='true';updateToggleButton($('#composer-schedule-toggle'),next);getComposerState(currentComposerMonthIndex).dirty=true;saveCurrentComposerDraft()});
$('#composer-notice-toggle').addEventListener('click',()=>{if(!currentCalendar||currentComposerMonthIndex<0)return;const next=$('#composer-notice-toggle').getAttribute('aria-pressed')!=='true';updateToggleButton($('#composer-notice-toggle'),next);getComposerState(currentComposerMonthIndex).dirty=true;saveCurrentComposerDraft()});
$('#media-upload').addEventListener('change',event=>{if(!currentCalendar||currentComposerMonthIndex<0)return;const input=event.target;const rawFiles=[...input.files].slice(0,10);const state=getComposerState(currentComposerMonthIndex);state.media=rawFiles.map(file=>({name:file.name,type:file.type,size:file.size,dataUrl:''}));state.dirty=true;renderMediaPreview(state.media);updateCalendarStats();rawFiles.forEach((file,index)=>{if(!file.type.startsWith('image/'))return;const reader=new FileReader();reader.onload=()=>{state.media[index].dataUrl=String(reader.result||'');renderMediaPreview(state.media)};reader.readAsDataURL(file)});input.value=''});

$('#generation-mode-template').addEventListener('click',()=>setGenerationMode('template'));
$('#generation-mode-ai').addEventListener('click',()=>setGenerationMode('ai'));
$('#ai-provider-codex').addEventListener('click',()=>selectAiProvider('codex'));
$('#ai-provider-claude').addEventListener('click',()=>selectAiProvider('claude'));
$('#ai-generate-button').addEventListener('click',requestAiMaterialGeneration);
$('#ai-question-submit').addEventListener('click',()=>{try{const answers=collectAiAnswers();const action=pendingAiAction||{type:'generate'};runAiAction(action,answers)}catch(error){$('#ai-error').textContent=error.message}});
$('#setup-codex-action').addEventListener('click',()=>startProviderLogin('codex'));
$('#setup-claude-action').addEventListener('click',()=>startProviderLogin('claude'));
$('#setup-refresh-status').addEventListener('click',loadAiProviders);

$('#research-form').addEventListener('submit',async event=>{event.preventDefault();if(previewBusy)return;resetIdentityPreview();$('#research-error').textContent='';setPreviewBusy('research',true);try{const data=await post('/api/research',{url:$('#place_url').value.trim()});populateIdentity(data.identity);renderMarketingBrief(data.marketing_brief,data.identity_candidates);showPreviewSection($('#identity-section'),$('#identity-title'))}catch(error){$('#research-error').textContent=error.message}finally{setPreviewBusy('research',false)}});
$('#calendar-button').addEventListener('click',async()=>{if(previewBusy||!identityPreview)return;$('#calendar-error').textContent='';const year=$('#publish_year').value.trim();if(!/^[0-9]{4}$/.test(year)||year==='0000'){$('#calendar-error').textContent='발행 연도를 4자리 숫자로 입력해 주세요.';return}setPreviewBusy('calendar',true);try{const data=await requestCalendarWithSnapshotRefresh();$('#calendar-error').textContent='';renderMonthlyCalendar(data);showPreviewSection($('#calendar-section'),$('#calendar-title'))}catch(error){$('#calendar-error').textContent=error.message}finally{setPreviewBusy('calendar',false)}});
$('#modal-close').addEventListener('click',closeCalendarModal);$('#calendar-modal').addEventListener('click',event=>{if(event.target===$('#calendar-modal'))closeCalendarModal()});document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!$('#calendar-modal').hidden)closeCalendarModal()});

loadAiProviders();


</script></body></html>'''.encode("utf-8")


class WebUiHandler(BaseHTTPRequestHandler):
    server_version = "LocalDraftUI/1"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)

    def do_GET(self) -> None:
        if not self._trusted_request():
            return
        if self.path == "/health":
            self._json(200, _r0_health_payload())
            return
        if self.path == "/api/contract":
            self._json(200, _local_ui_contract_payload())
            return
        if self.path == "/api/ai/providers":
            fetch_site_values = self._header_values("Sec-Fetch-Site")
            if fetch_site_values not in ([], ["same-origin"]):
                self._json_error(403, "허용되지 않은 요청입니다.")
                return
            providers = self.server.subscription_ai_service.provider_statuses()  # type: ignore[attr-defined]
            self._json(
                200,
                {
                    "scope": "PREVIEW_ONLY",
                    "selection_mode": "MANUAL_NO_AUTO_FALLBACK",
                    "credential_capture": False,
                    "providers": providers,
                },
            )
            return
        if self.path != "/":
            self._json_error(404, "요청한 경로를 찾을 수 없습니다.")
            return
        self._send(200, _HTML, "text/html; charset=utf-8")

    def do_POST(self) -> None:
        if not self._trusted_request():
            return
        if self.path not in (
            "/api/research",
            "/api/calendar",
            "/api/generate",
            "/api/select",
            "/api/ai/providers/login",
            "/api/ai/materials",
            "/api/ai/materials/regenerate",
        ):
            self._drain_rejected_body()
            self._json_error(404, "요청한 경로를 찾을 수 없습니다.")
            return
        try:
            payload = self._read_json()
            if payload is None:
                return
            if self.path == "/api/research":
                result = self._research(payload)
            elif self.path == "/api/calendar":
                result = self._calendar(payload)
            elif self.path == "/api/generate":
                result = self._generate(payload)
            elif self.path == "/api/select":
                result = self._select(payload)
            elif self.path == "/api/ai/providers/login":
                result = self._ai_login(payload)
            elif self.path == "/api/ai/materials":
                result = self._ai_materials(payload)
            elif self.path == "/api/ai/materials/regenerate":
                result = self._ai_regenerate(payload)
        except (InvalidBrowserCaptureUrl, InvalidPublicPlaceUrl):
            self._json_error(400, "Place URL을 확인해 주세요.", "INVALID_PUBLIC_PLACE_URL")
            return
        except InsufficientPublicDataError:
            self._json_error(422, "공개 정보만으로 매장명과 업종을 확인할 수 없습니다.", "INSUFFICIENT_PUBLIC_DATA")
            return
        except ResearchSnapshotMismatchError:
            self._json_error(409, "조사 결과가 변경됐습니다. URL을 다시 조사해 주세요.", "RESEARCH_SNAPSHOT_MISMATCH")
            return
        except IdentityNotConfirmedError:
            self._json_error(409, "매장 정체성을 먼저 확인해 주세요.", "IDENTITY_NOT_CONFIRMED")
            return
        except UngroundedCandidateError:
            self._json_error(422, "공개 근거로 확인되지 않은 문안이 생성되어 중단했습니다.", "UNGROUNDED_CANDIDATE")
            return
        except ProviderLoginRequired:
            self._json_error(409, "선택한 AI에 먼저 로그인해 주세요.", "AI_LOGIN_REQUIRED")
            return
        except ProviderUnavailable:
            self._json_error(503, "선택한 AI를 현재 사용할 수 없습니다.", "AI_PROVIDER_UNAVAILABLE")
            return
        except ProviderExecutionError:
            self._json_error(503, "선택한 AI가 요청을 완료하지 못했습니다.", "AI_PROVIDER_FAILED")
            return
        except AiOutputRejected:
            self._json_error(422, "AI 결과가 근거·형식 검사를 통과하지 못했습니다.", "AI_OUTPUT_REJECTED")
            return
        except AiBusy:
            self._json_error(409, "다른 AI 생성 작업이 진행 중입니다.", "AI_BUSY")
            return
        except InvalidAiProviderError:
            self._json_error(400, "AI 선택값을 확인해 주세요.", "INVALID_AI_PROVIDER")
            return
        except InvalidTransitionError:
            self._json_error(409, "이미 선택이 완료된 후보입니다.")
            return
        except (TypeError, ValueError, KeyError):
            self._json_error(400, "입력값을 확인해 주세요.")
            return
        except Exception:
            self._json_error(500, "초안을 처리하지 못했습니다.")
            return
        self._json(202 if self.path == "/api/ai/providers/login" else 200, result)

    def _unsupported_method(self) -> None:
        if self._trusted_request():
            self._drain_rejected_body()
            self._json_error(404, "요청한 경로를 찾을 수 없습니다.")

    do_HEAD = _unsupported_method
    do_PUT = _unsupported_method
    do_PATCH = _unsupported_method
    do_DELETE = _unsupported_method
    do_OPTIONS = _unsupported_method
    do_CONNECT = _unsupported_method
    do_TRACE = _unsupported_method

    def _trusted_request(self) -> bool:
        expected_host = f"{HOST}:{self.server.server_address[1]}"
        host_values = self._header_values("Host")
        if host_values != [expected_host]:
            self._drain_rejected_body()
            self._json_error(403, "허용되지 않은 요청입니다.")
            return False
        origin_values = self._header_values("Origin")
        expected_origin = [f"http://{expected_host}"]
        if self.command == "POST" and origin_values != expected_origin:
            self._drain_rejected_body()
            self._json_error(403, "허용되지 않은 요청입니다.")
            return False
        if self.command != "POST" and origin_values not in ([], expected_origin):
            self._drain_rejected_body()
            self._json_error(403, "허용되지 않은 요청입니다.")
            return False
        return True

    def _header_values(self, name: str) -> list[str]:
        get_all = getattr(self.headers, "get_all", None)
        if callable(get_all):
            return list(get_all(name) or [])
        value = self.headers.get(name)
        return [] if value is None else [value]

    def _drain_rejected_body(self) -> None:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return
        try:
            length = int(raw_length)
        except ValueError:
            self.close_connection = True
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self.close_connection = True
            return
        if length == 0:
            return
        try:
            body = self.rfile.read(length)
        except (TimeoutError, socket.timeout):
            self.close_connection = True
            return
        if len(body) != length:
            self.close_connection = True

    def _read_json(self) -> dict[str, object] | None:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else -1
        except ValueError:
            length = -1
        if length < 0:
            self._json_error(411, "요청 크기를 확인할 수 없습니다.")
            return None
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            self._json_error(413, "요청 본문은 1 MiB 이하여야 합니다.")
            return None
        self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)
        try:
            raw_body = self.rfile.read(length)
        except (TimeoutError, socket.timeout):
            self.close_connection = True
            self._json_error(408, "요청 본문 전송 시간이 초과되었습니다.")
            return None
        if len(raw_body) != length:
            self.close_connection = True
            self._json_error(400, "요청 본문이 완전하지 않습니다.")
            return None
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            self._json_error(415, "JSON 형식의 요청만 허용됩니다.")
            return None
        try:
            value = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json_error(400, "올바른 JSON을 입력해 주세요.")
            return None
        if type(value) is not dict:
            self._json_error(400, "JSON 객체를 입력해 주세요.")
            return None
        return value

    def _generate(self, payload: dict[str, object]) -> dict[str, object]:
        if set(payload) != _GENERATE_KEYS or any(type(payload[key]) is not str for key in _GENERATE_KEYS):
            raise ValueError("invalid generation input")
        material = cast(str, payload["material"])
        facts = tuple(line.strip() for line in cast(str, payload["facts"]).splitlines() if line.strip())
        forbidden = tuple(term.strip() for term in re.split(r"[,\r\n]+", cast(str, payload["forbidden_terms"])) if term.strip())
        request = DraftGenerationRequest.from_dict(
            {
                "store_id": "local-ui-store",
                "source_materials": [{"source_id": "local-ui-material", "text": material}],
                "facts": [
                    {"fact_id": f"local-ui-fact-{index}", "text": fact, "source_ids": ["local-ui-material"]}
                    for index, fact in enumerate(facts, start=1)
                ],
                "forbidden_terms": list(forbidden),
                "publish_at": None,
            }
        )
        return self.server.service.generate(request)  # type: ignore[attr-defined]

    def _research(self, payload: dict[str, object]) -> dict[str, object]:
        if set(payload) != _RESEARCH_KEYS or type(payload["url"]) is not str:
            raise ValueError("invalid research input")
        result = self.server.research_service.research(cast(str, payload["url"]))  # type: ignore[attr-defined]
        if type(result) is not dict:
            raise ValueError("invalid research result")
        identity = self._record_research_result(result)
        candidates = _one_line_identity_candidates(identity)
        return {
            "identity": identity,
            "source_status": "TEMPLATE_RESPONSE_VERIFIED",
            "facts": _identity_facts(identity),
            "identity_candidates": candidates,
            "marketing_brief": _marketing_brief(identity, candidates),
            "blocked_reason": None,
        }

    def _record_research_result(self, result: object) -> dict[str, object]:
        if type(result) is not dict or "research_id" in result:
            raise ValueError("invalid research result")
        result = dict(result)
        result.pop("thumbnail_url", None)
        status = result.get("status")
        if status not in {"NEEDS_CONFIRMATION", "INSUFFICIENT_PUBLIC_DATA", "OWNER_CONFIRMATION_REQUIRED"}:
            raise ValueError("invalid research status")
        snapshot = json.loads(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
        snapshot["owner_facts_revision"] = None
        if status == "INSUFFICIENT_PUBLIC_DATA":
            public_place_id = snapshot.get("public_place_id")
            if type(public_place_id) is not str or not public_place_id.isdigit():
                raise InsufficientPublicDataError("public Place ID is unavailable")
            owner_facts = self.server.repository.get_latest_owner_facts(public_place_id)  # type: ignore[attr-defined]
            if owner_facts is None:
                snapshot["status"] = "OWNER_CONFIRMATION_REQUIRED"
            else:
                for key in _OWNER_EDITABLE_IDENTITY_KEYS:
                    snapshot[key] = owner_facts[key]
                canonical_url = snapshot.get("canonical_url")
                if type(canonical_url) is not str:
                    raise ValueError("canonical research URL is missing")
                snapshot["source_claims"] = _owner_fact_claims(snapshot, canonical_url)
                snapshot["owner_facts_revision"] = owner_facts["revision"]
                snapshot["status"] = "OWNER_FACTS_NEEDS_CONFIRMATION"
        encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        research_id = hashlib.sha256(b"naver-place-news:research-snapshot:v2\x00" + encoded).hexdigest()
        response = snapshot | {"research_id": research_id}
        snapshots = self.server.research_snapshots  # type: ignore[attr-defined]
        with self.server.research_snapshots_lock:  # type: ignore[attr-defined]
            snapshots.pop(research_id, None)
            snapshots[research_id] = snapshot
            while len(snapshots) > _MAX_RESEARCH_SNAPSHOTS:
                snapshots.pop(next(iter(snapshots)))
        return response

    def _calendar(self, payload: dict[str, object]) -> dict[str, object]:
        identity = payload.get("identity")
        if type(identity) is not dict:
            raise ValueError("identity is required")
        research_id = identity.get("research_id")
        if type(research_id) is not str:
            raise ResearchSnapshotMismatchError("research snapshot is missing")
        with self.server.research_snapshots_lock:  # type: ignore[attr-defined]
            snapshot = self.server.research_snapshots.get(research_id)  # type: ignore[attr-defined]
        if snapshot is None:
            raise ResearchSnapshotMismatchError("research snapshot does not match")
        owner_confirmation = snapshot.get("status") in _OWNER_CONFIRMATION_STATUSES
        editable_keys = _OWNER_EDITABLE_IDENTITY_KEYS if owner_confirmation else frozenset()
        immutable_keys = (_IMMUTABLE_IDENTITY_KEYS - editable_keys) & _CALENDAR_IDENTITY_KEYS
        if any(identity.get(key) != snapshot.get(key) for key in immutable_keys):
            raise ResearchSnapshotMismatchError("research snapshot does not match")

        request_payload = payload | {"identity": _calendar_identity_payload(identity)}
        identity_evidence = "PUBLIC_PAGE"
        owner_facts_payload = None
        if owner_confirmation:
            canonical_url = snapshot.get("canonical_url")
            public_place_id = snapshot.get("public_place_id")
            if type(canonical_url) is not str or type(public_place_id) is not str:
                raise ValueError("owner facts require a canonical URL and Place ID")
            prepared_identity = dict(identity)
            prepared_identity["source_claims"] = _owner_fact_claims(prepared_identity, canonical_url)
            prepared_identity["status"] = "OWNER_CONFIRMED"
            request_payload = payload | {"identity": _calendar_identity_payload(prepared_identity)}
            identity_evidence = "OWNER_CONFIRMED"
            owner_facts_payload = {
                "public_place_id": public_place_id,
                "canonical_url": canonical_url,
                **{key: prepared_identity.get(key) for key in _OWNER_EDITABLE_IDENTITY_KEYS},
            }

        request = MonthlyCalendarRequest.from_dict(request_payload)
        result = self.server.calendar_generator.generate(request)  # type: ignore[attr-defined]
        owner_facts_revision = None
        if owner_facts_payload is not None:
            owner_facts_revision = self.server.repository.save_owner_facts(owner_facts_payload)  # type: ignore[attr-defined]
        return result | {
            "identity_evidence": identity_evidence,
            "owner_facts_revision": owner_facts_revision,
        }

    def _ai_login(self, payload: dict[str, object]) -> dict[str, object]:
        if set(payload) != _AI_LOGIN_KEYS or payload.get("provider") not in {"codex", "claude"}:
            raise InvalidAiProviderError("invalid AI provider")
        result = self.server.subscription_ai_service.start_login(payload["provider"])  # type: ignore[attr-defined]
        return result | {"scope": "LOCAL_AUTH_ONLY"}

    def _ai_materials(self, payload: dict[str, object]) -> dict[str, object]:
        if set(payload) != _AI_MATERIAL_KEYS:
            raise ValueError("invalid AI material input")
        identity = self._ai_identity(payload.get("identity"))
        return self.server.subscription_ai_service.generate_materials(  # type: ignore[attr-defined]
            provider_id=cast(str, payload["provider"]),
            identity=identity,
            answers=cast(list[dict[str, object]], payload["answers"]),
            forbidden_terms=cast(list[str], payload["forbidden_terms"]),
        )

    def _ai_regenerate(self, payload: dict[str, object]) -> dict[str, object]:
        if set(payload) != _AI_REGENERATE_KEYS:
            raise ValueError("invalid AI regeneration input")
        identity = self._ai_identity(payload.get("identity"))
        return self.server.subscription_ai_service.regenerate_month(  # type: ignore[attr-defined]
            provider_id=cast(str, payload["provider"]),
            identity=identity,
            answers=cast(list[dict[str, object]], payload["answers"]),
            month=cast(int, payload["month"]),
            existing_materials=cast(list[dict[str, object]], payload["existing_materials"]),
            user_direction=cast(str, payload["user_direction"]),
            forbidden_terms=cast(list[str], payload["forbidden_terms"]),
        )

    def _ai_identity(self, value: object) -> dict[str, object]:
        if type(value) is not dict or value.get("confirmed") is not True:
            raise IdentityNotConfirmedError("identity is not confirmed")
        identity = value
        research_id = identity.get("research_id")
        if type(research_id) is not str:
            raise ResearchSnapshotMismatchError("research snapshot is missing")
        with self.server.research_snapshots_lock:  # type: ignore[attr-defined]
            snapshot = self.server.research_snapshots.get(research_id)  # type: ignore[attr-defined]
        if snapshot is None:
            raise ResearchSnapshotMismatchError("research snapshot does not match")

        owner_confirmation = snapshot.get("status") in _OWNER_CONFIRMATION_STATUSES
        editable_keys = _OWNER_EDITABLE_IDENTITY_KEYS if owner_confirmation else frozenset()
        immutable_keys = (_IMMUTABLE_IDENTITY_KEYS - editable_keys) & _CALENDAR_IDENTITY_KEYS
        if any(identity.get(key) != snapshot.get(key) for key in immutable_keys):
            raise ResearchSnapshotMismatchError("research snapshot does not match")

        prepared = dict(snapshot)
        if owner_confirmation:
            canonical_url = snapshot.get("canonical_url")
            if type(canonical_url) is not str:
                raise ValueError("owner facts require a canonical URL")
            for key in _OWNER_EDITABLE_IDENTITY_KEYS:
                prepared[key] = identity.get(key)
            prepared["source_claims"] = _owner_fact_claims(prepared, canonical_url)
            prepared["status"] = "OWNER_CONFIRMED"
        prepared["research_id"] = research_id
        prepared["owner_facts_revision"] = snapshot.get("owner_facts_revision")
        prepared["confirmed"] = True
        return {key: prepared.get(key) for key in _AI_IDENTITY_KEYS}

    def _select(self, payload: dict[str, object]) -> dict[str, object]:
        if set(payload) != _SELECT_KEYS or any(type(payload[key]) is not str for key in _SELECT_KEYS):
            raise ValueError("invalid selection input")
        result = self.server.service.select(  # type: ignore[attr-defined]
            cast(str, payload["generation_id"]), cast(str, payload["candidate_id"])
        )
        draft = self.server.repository.get(cast(str, result["draft_id"]))  # type: ignore[attr-defined]
        return result | {"title": draft["title"], "body": draft["body"]}

    def _json_error(self, status: int, message: str, code: str = "REQUEST_ERROR") -> None:
        self._json(status, {"error": message, "code": code})

    def _json(self, status: int, value: dict[str, object]) -> None:
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in _SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def _owner_fact_claims(identity: dict[str, object], canonical_url: str) -> list[dict[str, str]]:
    values: list[tuple[str, str]] = []
    for field, key in (
        ("NAME", "display_name"),
        ("CATEGORY", "category"),
        ("DESCRIPTION", "description"),
        ("ADDRESS", "address"),
    ):
        text = identity.get(key)
        if type(text) is not str:
            raise ValueError(f"{key} must be text")
        if text:
            values.append((field, text))
    offerings = identity.get("offerings")
    if type(offerings) is not list or any(type(item) is not str for item in offerings):
        raise ValueError("offerings must be a string list")
    values.extend(("OFFERING", item) for item in offerings)
    return [
        {
            "claim_id": claim_id_for(field, text, canonical_url, "OWNER_FACTS"),
            "field": field,
            "text": text,
            "source_url": canonical_url,
            "evidence_type": "OWNER_FACTS",
        }
        for field, text in values
    ]


def _calendar_identity_payload(identity: dict[str, object]) -> dict[str, object]:
    return {key: identity.get(key) for key in _CALENDAR_IDENTITY_KEYS}


def _string_value(identity: dict[str, object], key: str) -> str:
    value = identity.get(key)
    return value if type(value) is str else ""


def _string_list(identity: dict[str, object], key: str) -> list[str]:
    value = identity.get(key)
    if type(value) is not list:
        return []
    return [item for item in value if type(item) is str]


def _identity_facts(identity: dict[str, object]) -> dict[str, object]:
    return {
        "name": _string_value(identity, "display_name"),
        "category": _string_value(identity, "category"),
        "description": _string_value(identity, "description"),
        "address": _string_value(identity, "address"),
        "menus_or_services": _string_list(identity, "offerings"),
        "keywords": _string_list(identity, "identity_keywords"),
        "ai_briefing": _string_value(identity, "ai_briefing"),
    }


def _fit_identity_line(parts: list[str]) -> str:
    cleaned = [part.strip() for part in parts if part.strip()]
    for size in range(len(cleaned), 0, -1):
        text = " ".join(cleaned[:size])
        if len(text) <= 30:
            return text
    return cleaned[0][:30] if cleaned else "알 수 없음"


def _one_line_identity_candidates(identity: dict[str, object]) -> list[dict[str, object]]:
    name = _string_value(identity, "display_name")
    category = _string_value(identity, "category")
    description = _string_value(identity, "description")
    offerings = _string_list(identity, "offerings")
    keywords = _string_list(identity, "identity_keywords")
    primary_offering = offerings[0] if offerings else ""
    primary_keyword = next((keyword for keyword in keywords if keyword not in {category, primary_offering}), "")
    brief_word = description.split()[0] if description else ""
    specs = (
        ("대표성", [name, category], ["name", "category"]),
        ("차별점", [primary_offering, category or name], ["menus_or_services", "category"]),
        ("방문이유", [primary_keyword or brief_word, primary_offering or category or name], ["keywords", "menus_or_services"]),
    )
    candidates: list[dict[str, object]] = []
    for angle, parts, evidence in specs:
        text = _fit_identity_line(parts)
        candidates.append(
            {
                "text": text,
                "char_count": len(text),
                "angle": angle,
                "evidence": [item for item in evidence if item],
            }
        )
    return candidates


def _keyword_review_items(identity: dict[str, object]) -> list[dict[str, object]]:
    value = identity.get("keyword_reviews")
    if type(value) is not list:
        return []
    items: list[dict[str, object]] = []
    for item in value:
        if type(item) is not dict:
            continue
        keyword = item.get("keyword")
        count = item.get("count")
        if type(keyword) is str and keyword.strip() and type(count) is int and count >= 0:
            items.append({"keyword": keyword.strip(), "count": count})
        if len(items) >= 20:
            break
    return items


def _marketing_inferences(
    identity: dict[str, object],
    representative_items: list[dict[str, object]],
    keyword_reviews: list[dict[str, object]],
    amenities: list[str],
) -> list[dict[str, object]]:
    inferences: list[dict[str, object]] = []
    if representative_items:
        names = ", ".join(cast(str, item["name"]) for item in representative_items[:3])
        inferences.append(
            {
                "text": "처음 방문 고객을 위한 대표 항목 안내가 필요함",
                "reason": f"대표 항목: {names}",
                "confidence": "medium",
                "needs_confirmation": True,
            }
        )
    if keyword_reviews:
        top = keyword_reviews[0]
        count = cast(int, top["count"])
        confidence = "high" if count >= 1000 else "medium"
        inferences.append(
            {
                "text": "고객 리뷰 반응을 새소식 문구에 반영할 수 있음",
                "reason": f"{top['keyword']} 키워드 {count}회",
                "confidence": confidence,
                "needs_confirmation": True,
            }
        )
    if amenities:
        inferences.append(
            {
                "text": "방문 전환을 위해 편의 정보를 함께 안내할 수 있음",
                "reason": "편의 정보: " + ", ".join(amenities[:4]),
                "confidence": "medium",
                "needs_confirmation": True,
            }
        )
    category = _string_value(identity, "category")
    if len(inferences) < 3 and category:
        inferences.append(
            {
                "text": "업종 검색 의도를 반영한 소개 문구가 필요함",
                "reason": f"업종 값: {category}",
                "confidence": "low",
                "needs_confirmation": True,
            }
        )
    brief = _string_value(identity, "ai_briefing")
    if len(inferences) < 3 and brief:
        inferences.append(
            {
                "text": "AI 브리핑 요약을 고객용 표현으로 다듬을 수 있음",
                "reason": "AI 브리핑 데이터 있음",
                "confidence": "low",
                "needs_confirmation": True,
            }
        )
    return inferences[:3]


def _news_material_cards(
    identity: dict[str, object],
    representative_items: list[dict[str, object]],
    keyword_reviews: list[dict[str, object]],
    amenities: list[str],
) -> list[dict[str, object]]:
    name = _string_value(identity, "display_name") or "매장"
    category = _string_value(identity, "category") or "업종"
    address = _string_value(identity, "address")
    description = _string_value(identity, "description")
    location = _marketing_location_focus(description, address)
    topic = _marketing_topic_focus(description, category)
    offering_names = [cast(str, item["name"]) for item in representative_items if type(item.get("name")) is str]
    primary_food = offering_names[0] if offering_names else topic
    amenity_names = _natural_amenity_names(amenities)
    amenity_text = ", ".join(amenity_names[:5]) if amenity_names else "필요한 편의 정보"
    amenity_fragment = _amenity_sentence_fragment(amenity_names)
    scene = _store_scene_surface(category, description, offering_names)
    location_fact = location if location else address or "방문 전 볼 위치"
    primary_food_object = _object_marked(primary_food)

    month_surfaces = [
        (
            "새해 첫 저녁은 천천히",
            f"1월에는 새로 잡는 약속이 많아집니다. {name}에서 {primary_food_object} 생각하고 있다면 {location_fact}와 예약 여부를 먼저 봐두시면 좋습니다.",
            ["NAME", "CATEGORY", *(_evidence_for_offering(primary_food, offering_names)), *_location_evidence(description, address)],
        ),
        (
            "추운 날엔 가까운 자리부터",
            f"2월처럼 아직 찬 바람이 남은 달에는 멀리 움직이는 약속보다 가까운 저녁이 반가울 때가 있습니다. 오시기 전 {location_fact}를 미리 살펴봐 주세요.",
            ["NAME", *_location_evidence(description, address)],
        ),
        (
            "봄 약속 전 예약부터",
            f"3월에는 미뤄둔 모임을 다시 잡기 좋습니다. 여럿이 오시는 날이라면 예약을 먼저 챙겨주세요. {amenity_fragment}도 같이 봐두시면 편합니다.",
            ["NAME", "AMENITIES"],
        ),
        (
            "비 오는 날 골목 저녁",
            f"4월에는 날씨가 금방 바뀌는 날도 있습니다. 그런 날엔 {location_fact}처럼 동선을 짧게 잡고, {primary_food_object} 앞에 두고 천천히 앉는 저녁도 좋습니다.",
            ["NAME", "CATEGORY", *(_evidence_for_offering(primary_food, offering_names)), *_location_evidence(description, address)],
        ),
        (
            "함께 오는 사람에 맞춰서",
            f"5월에는 가족이나 지인과 함께 오는 자리가 늘어납니다. 동반 손님이 있다면 {amenity_text} 같은 편의 정보를 방문 전 한 번 봐두시면 좋습니다.",
            ["NAME", "AMENITIES"],
        ),
        (
            "퇴근 후 모임은 가볍게",
            f"6월 저녁 약속은 너무 거창하지 않아도 좋습니다. {category} 한 끼를 생각한다면 {name}까지 오는 길과 예약 여부를 먼저 챙겨주세요.",
            ["NAME", "CATEGORY"],
        ),
        (
            "더운 날엔 동선부터 줄이기",
            f"7월처럼 더운 달에는 가까운 동선이 더 크게 느껴집니다. {location_fact}를 먼저 살펴보고, 도착 전 필요한 편의 정보도 함께 확인해 주세요.",
            ["NAME", *_location_evidence(description, address), "AMENITIES"],
        ),
        (
            "여름 저녁, 예약 먼저",
            f"8월 저녁 모임은 인원과 시간을 먼저 정해두면 훨씬 편합니다. 단체 방문을 생각한다면 예약과 {amenity_fragment}를 미리 챙겨봐 주세요.",
            ["NAME", "AMENITIES"],
        ),
        (
            "가을 첫 모임을 잡는다면",
            f"9월에는 다시 약속이 많아지는 시기입니다. 처음 오시는 분과 함께라면 {location_fact}를 먼저 공유해 주세요. 가까워도 방향을 봐두면 더 편합니다.",
            ["NAME", *_location_evidence(description, address)],
        ),
        (
            "골목 저녁이 좋아지는 달",
            f"10월 저녁에는 천천히 앉아 이야기 나누기 좋은 날이 많습니다. {scene} 앞에서 {primary_food} 이야기가 오가는 자리를 월간 새소식 소재로 잡아도 좋습니다.",
            ["NAME", "CATEGORY", *(_evidence_for_offering(primary_food, offering_names))],
        ),
        (
            "연말 전 모임은 미리",
            f"11월에는 연말 전에 한 번 보자는 이야기가 많아집니다. 여럿이 모이는 날이라면 예약을 먼저 챙기고, {amenity_fragment}도 함께 살펴봐 주세요.",
            ["NAME", "AMENITIES"],
        ),
        (
            "12월 모임 전 챙길 것",
            f"12월 약속은 날짜가 가까워질수록 정하기 어려울 수 있습니다. {name}에서 모일 예정이라면 인원, 예약, {location_fact}를 먼저 맞춰두시면 좋습니다.",
            ["NAME", *_location_evidence(description, address), "AMENITIES"],
        ),
    ]
    return [
        {
            "month": index,
            "month_label": f"{index}월",
            "title": title,
            "body": " ".join(body.split()),
            "evidence": [item for item in evidence if item],
        }
        for index, (title, body, evidence) in enumerate(month_surfaces, start=1)
    ]


def _marketing_location_focus(description: str, address: str) -> str:
    match = re.search(r"([가-힣A-Za-z0-9]+역[^,.]{0,28})", description)
    if match is not None:
        text = match.group(1).replace("2호선", " ").replace("에서", " ").replace("단 ", "")
        text = re.sub(r"([0-9]+)번출구", r"\1번 출구", text)
        text = re.sub(r"도보\s+([0-9]+분)$", r"도보 \1 거리", " ".join(text.split()))
        return text
    return address or "방문 전 확인한 위치"


def _marketing_topic_focus(description: str, category: str) -> str:
    words = [word.strip(" ,.;:()[]{}<>\"'“”‘’") for word in description.split()]
    words = [word for word in words if word and word not in {"맛집", "매장", "소개"}]
    if len(words) >= 2 and (words[0].endswith("로") or words[0].endswith("역")):
        return words[1]
    if len(words) >= 2:
        return " ".join(words[:2])
    if words:
        return words[0]
    return category


def _natural_amenity_names(amenities: list[str]) -> list[str]:
    replacements = {
        "단체 이용 가능": "단체 이용",
        "남/녀 화장실 구분": "남녀 화장실 구분",
        "남녀화장실구분": "남녀 화장실 구분",
    }
    values: list[str] = []
    for amenity in amenities:
        cleaned = " ".join(amenity.replace("·", " ").split())
        cleaned = replacements.get(cleaned, cleaned)
        if cleaned and cleaned not in values:
            values.append(cleaned)
    return values


def _amenity_sentence_fragment(amenities: list[str]) -> str:
    if not amenities:
        return "필요한 편의 정보"
    values: list[str] = []
    for amenity in amenities[:5]:
        value = "예약 여부" if amenity == "예약" else amenity
        if value not in values:
            values.append(value)
    return ", ".join(values) + " 같은 편의 정보"


def _object_marked(value: str) -> str:
    if not value:
        return value
    last = value[-1]
    code = ord(last)
    if 0xAC00 <= code <= 0xD7A3:
        particle = "을" if (code - 0xAC00) % 28 else "를"
    elif last.isdigit():
        particle = "을"
    else:
        particle = "를"
    return value + particle


def _store_scene_surface(category: str, description: str, offerings: list[str]) -> str:
    haystack = " ".join([category, description, *offerings])
    if any(token in haystack for token in ("막창", "고기", "육류", "구이", "삼겹", "불판")):
        return "불판"
    if any(token in haystack for token in ("카페", "커피", "디저트", "차")):
        return "테이블"
    return "식탁"


def _evidence_for_offering(value: str, offerings: list[str]) -> list[str]:
    return ["OFFERING"] if value in offerings else ["CATEGORY"]


def _location_evidence(description: str, address: str) -> list[str]:
    evidence: list[str] = []
    if description:
        evidence.append("DESCRIPTION")
    if address:
        evidence.append("ADDRESS")
    return evidence or ["NAME"]


def _review_reference_hint(identity: dict[str, object], keyword_reviews: list[dict[str, object]]) -> str:
    if keyword_reviews:
        keyword = cast(str, keyword_reviews[0]["keyword"])
        count = cast(int, keyword_reviews[0]["count"])
        return f"{keyword} 키워드는 {count:,}회로 참고할 수 있습니다."
    visitor = identity.get("visitor_review_count")
    blog = identity.get("blog_review_count")
    parts = []
    if type(visitor) is int and visitor >= 0:
        parts.append(f"방문자리뷰 {visitor:,}개")
    if type(blog) is int and blog >= 0:
        parts.append(f"블로그리뷰 {blog:,}개")
    if parts:
        return " / ".join(parts) + "는 방문 전 참고 자료로만 다룹니다."
    return "후기는 방문 전 참고 자료로만 다룹니다."


def _review_evidence(identity: dict[str, object], keyword_reviews: list[dict[str, object]]) -> list[str]:
    evidence: list[str] = []
    if keyword_reviews:
        evidence.append("KEYWORD_REVIEWS")
    if type(identity.get("visitor_review_count")) is int:
        evidence.append("VISITOR_REVIEW_COUNT")
    if type(identity.get("blog_review_count")) is int:
        evidence.append("BLOG_REVIEW_COUNT")
    return evidence or ["NAME"]


def _marketing_brief(identity: dict[str, object], candidates: list[dict[str, object]]) -> dict[str, object]:
    one_line = ""
    offerings = _string_list(identity, "offerings")[:20]
    for candidate in candidates:
        text = candidate.get("text")
        if type(text) is str and text and text != "알 수 없음":
            one_line = text
            break
    if not one_line:
        one_line = _fit_identity_line(
            [_string_value(identity, "display_name"), _string_value(identity, "category"), offerings[0] if offerings else ""]
        )
    representative_items = [
        {"name": item, "type": "menu_or_service", "source": "registered_template_response"}
        for item in offerings
    ]
    keyword_reviews = _keyword_review_items(identity)
    amenities = _string_list(identity, "amenities")[:20]
    basis = [
        text
        for text in (
            _string_value(identity, "display_name"),
            _string_value(identity, "category"),
            offerings[0] if offerings else "",
        )
        if text
    ]
    return {
        "one_line_identity": {
            "label": "한 줄 정체성",
            "text": one_line,
            "char_count": len(one_line),
            "basis": basis,
        },
        "representative_items": {
            "label": "대표 항목",
            "items": representative_items,
        },
        "customer_evidence": {
            "label": "고객이 남긴 증거",
            "keyword_reviews": keyword_reviews,
        },
        "visit_context": {
            "label": "편의·방문 상황",
            "amenities": amenities,
        },
        "news_material_cards": {
            "label": "12개월 새소식 소재",
            "items": _news_material_cards(identity, representative_items, keyword_reviews, amenities),
        },
        "marketing_inferences_to_verify": {
            "label": "확인이 필요한 추론",
            "items": _marketing_inferences(identity, representative_items, keyword_reviews, amenities),
        },
    }


class LocalThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True


def create_server(
    db_path: Path,
    port: int = 8765,
    *,
    research_service: object | None = None,
    api_runtime: object | None = None,
    calendar_generator: MonthlyPreviewGenerator | None = None,
    subscription_ai_service: object | None = None,
    app_data_dir: Path | None = None,
) -> ThreadingHTTPServer:
    repository = Repository(Path(db_path))
    repository.initialize()
    server = LocalThreadingHTTPServer((HOST, port), WebUiHandler)
    server.repository = repository  # type: ignore[attr-defined]
    server.service = DraftGenerationService(repository, TemplateCandidateGenerator())  # type: ignore[attr-defined]
    runtime = api_runtime if api_runtime is not None else load_default_registered_runtime()
    server.research_service = research_service or StoreResearchService(api_runtime=runtime)  # type: ignore[attr-defined]
    server.calendar_generator = calendar_generator or MonthlyPreviewGenerator()  # type: ignore[attr-defined]
    ai_scratch = Path(app_data_dir) / "runtime" / "ai" if app_data_dir is not None else Path("var/ai-runtime")
    server.subscription_ai_service = subscription_ai_service or SubscriptionAiService(  # type: ignore[attr-defined]
        {
            "codex": CodexCliProvider(scratch_root=ai_scratch),
            "claude": ClaudeCliProvider(scratch_root=ai_scratch),
        }
    )
    server.research_snapshots = {}  # type: ignore[attr-defined]
    server.research_snapshots_lock = threading.Lock()  # type: ignore[attr-defined]
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="127.0.0.1 전용 로컬 새소식 초안 UI")
    parser.add_argument("--db", type=Path, default=Path("var/local-ui.sqlite3"))
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    server = create_server(args.db, args.port)
    print(f"로컬 초안 UI: http://{HOST}:{server.server_address[1]}")
    print("종료하려면 Ctrl+C를 누르세요.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
