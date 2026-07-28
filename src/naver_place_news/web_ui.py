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

HOST = "127.0.0.1"
MAX_BODY_BYTES = 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 1.0
_GENERATE_KEYS = frozenset(("material", "facts", "forbidden_terms"))
_SELECT_KEYS = frozenset(("generation_id", "candidate_id"))
_RESEARCH_KEYS = frozenset(("url",))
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
_MAX_RESEARCH_SNAPSHOTS = 100
_MAX_CONCURRENT_RESEARCH = 4
R0_PREVIEW_MONTHS = 3
R0_PREVIEW_CANDIDATES_PER_MONTH = 3
PUBLISH_ENABLED = False
EXTERNAL_SUBMIT_ENABLED = False


class ResearchSnapshotMismatchError(ValueError):
    pass


class InsufficientPublicDataError(ValueError):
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
            "store-thumbnail",
            "store-name",
            "store-address",
            "visitor-review-count",
            "blog-review-count",
            "one-line-identity",
            "representative-items",
            "customer-evidence",
            "visit-context",
            "identity_tone",
            "owner_voice",
            "publish_year",
            "calendar-button",
        ],
        "forbidden_dom_ids": ["har_file", "identity_description", "identity_address"],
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
            "marketing_inferences_to_verify",
        ],
        "research_data_source": "REGISTERED_HAR_API_TEMPLATE",
        "runtime_har_upload_required": False,
    }

_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data: https://search.pstatic.net https://ldb-phinf.pstatic.net; "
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
<title>로컬 새소식 초안 만들기</title>
<style>
:root{color-scheme:light;--primary:#2563EB;--bg:#F8FAFC;--text:#1E293B;--card:#FFFFFF;--border:#CBD5E1;--danger:#B91C1C}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{width:min(100% - 32px,800px);margin:32px auto 48px}.hero{margin-bottom:24px}h1{font-size:clamp(1.75rem,6vw,2.25rem);line-height:1.2;margin:0 0 8px}.notice{padding:16px;border:1px solid #93C5FD;border-radius:12px;background:#EFF6FF;font-weight:700}
.steps{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;padding:0;margin:24px 0;list-style:none}.steps li{padding:8px;text-align:center;border-bottom:3px solid var(--border);font-weight:700}.steps .active{border-color:var(--primary);color:var(--primary)}
.card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:24px;margin:0 0 24px;box-shadow:0 1px 2px rgb(15 23 42/.05)}h2{margin:0 0 16px;font-size:1.25rem}h3{margin:0 0 8px}label,.label{display:block;font-weight:700;margin:16px 0 4px}.helper{display:block;color:#475569;font-size:.9rem;margin-bottom:8px}input,textarea{display:block;width:100%;padding:12px;border:1px solid var(--border);border-radius:8px;background:#fff;color:var(--text);font:inherit}textarea{min-height:112px;resize:vertical}input[readonly],textarea[readonly]{background:#F1F5F9;color:#334155}.identity-grid{display:grid;grid-template-columns:1fr 1fr;gap:0 16px}.scope{display:inline-block;padding:4px 8px;border-radius:999px;background:#FEF3C7;color:#92400E;font-weight:800}.month-grid{display:grid;gap:16px}.month{border-top:1px solid var(--border);padding-top:16px}.preview-card{border:1px solid var(--border);border-radius:10px;padding:16px;margin-top:12px}.preview-card p{white-space:pre-wrap}.preview-card small{display:block;overflow-wrap:anywhere}.style{font-size:.8rem;font-weight:900;letter-spacing:.04em;color:#1D4ED8}.json-output{white-space:pre-wrap;overflow-wrap:anywhere;background:#0F172A;color:#E2E8F0;border-radius:10px;padding:16px;font-size:.85rem}.divider{margin:40px 0 24px;border:0;border-top:1px solid var(--border)}#forbidden_terms,#monthly_forbidden_terms{min-height:80px}
button{min-height:44px;border:0;border-radius:8px;padding:10px 16px;background:var(--primary);color:#fff;font:700 1rem/1.4 inherit;cursor:pointer;transition:background-color 180ms,transform 180ms}button:hover{background:#1D4ED8}button:disabled{opacity:.55;cursor:not-allowed}button:active:not(:disabled){transform:translateY(1px)}:focus-visible{outline:3px solid #F59E0B;outline-offset:3px}.actions{display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end;margin-top:16px}
.error{min-height:24px;color:var(--danger);font-weight:700;margin:8px 0}.loading{color:var(--primary);font-weight:700}.candidates{display:grid;gap:16px}.candidate{display:none;position:relative;border:2px solid var(--border);border-radius:10px;padding:16px 16px 16px 52px;cursor:pointer;min-height:88px}.candidate.visible{display:block}.candidate:has(input:checked){border-color:var(--primary);background:#EFF6FF}.candidate input{position:absolute;left:16px;top:20px;width:24px;height:24px;accent-color:var(--primary)}.candidate strong,.candidate span{display:block}.candidate span{margin-top:4px;white-space:pre-wrap}.result{border-left:4px solid var(--primary)}.result [data-body]{white-space:pre-wrap}.state{display:inline-block;padding:4px 8px;border-radius:999px;background:#DBEAFE;color:#1E40AF;font-weight:800}
[hidden]{display:none!important}@media(max-width:520px){main{width:min(100% - 24px,800px);margin-top:24px}.card{padding:16px}.steps{font-size:.875rem}.actions button{width:100%}.identity-grid{grid-template-columns:1fr}}@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
</style>
</head>
<body><main>
<header class="hero"><h1>로컬 새소식 초안 만들기</h1><p>입력한 자료와 확인된 사실만 사용해 후보 3개를 만듭니다.</p><p class="notice">이 화면은 초안만 저장하며 승인·예약·게시하지 않습니다.</p></header>
<section class="card" aria-labelledby="research-title"><h2 id="research-title">플레이스 URL로 매장 정체성 조사</h2>
<p class="helper">사전에 HAR에서 추출·등록한 API 값으로, 입력한 네이버 Place URL의 매장정보를 조회합니다. 매번 HAR 파일을 첨부하지 않습니다.</p>
<form id="research-form"><label for="place_url">네이버 플레이스 URL</label><input id="place_url" name="place_url" type="url" required autocomplete="url" placeholder="https://map.naver.com/p/entry/place/1234567890">
<p id="research-error" class="error" role="alert" aria-live="assertive"></p><p id="research-loading" class="loading" role="status" hidden>매장 정보를 확인하는 중입니다…</p><div class="actions"><button id="research-button" type="submit">매장정보 조사</button></div></form></section>
<section id="identity-section" class="card" aria-labelledby="identity-title" hidden><h2 id="identity-title" tabindex="-1">매장 정체성 확인</h2>
<p id="identity-source-note" class="notice">아래 사실을 확인한 뒤에만 월별 미리보기를 만듭니다. 공개 ID는 내부 업체 ID로 사용하지 않습니다.</p>
<form id="identity-form"><div class="identity-grid">
<div><label for="identity_name">매장명</label><input id="identity_name" required readonly></div>
<div><label for="identity_category">업종</label><input id="identity_category" required readonly></div>
</div><label for="identity_description">공개 소개</label><textarea id="identity_description" readonly></textarea>
<label for="identity_address">공개 주소</label><input id="identity_address" readonly>
<label for="identity_offerings">공개 상품·서비스</label><textarea id="identity_offerings" readonly></textarea>
<div class="identity-grid"><div><label for="identity_keywords">정체성 키워드</label><input id="identity_keywords"></div><div><label for="identity_tone">문체 방향</label><input id="identity_tone" required></div></div>
<label for="start_month">시작 월</label><input id="start_month" type="month" required>
<label for="monthly_forbidden_terms">월별 초안 금지어</label><textarea id="monthly_forbidden_terms">최고, 무조건, 전문가가 인정한</textarea>
<p class="helper">결과는 <span class="scope">PREVIEW_ONLY</span>입니다. 각 월에 FRIENDLY, INFORMATIONAL, CALL_TO_ACTION 세 후보를 만듭니다.</p>
<details><summary id="source-claims-summary">확인된 공개 근거</summary><ul id="source-claims"></ul></details>
<section aria-labelledby="identity-candidates-title"><h3 id="identity-candidates-title">30자 이내 한 줄 정체성 후보</h3><ol id="identity-candidates"></ol></section>
<section aria-labelledby="marketing-brief-title"><h3 id="marketing-brief-title">프론트엔드용 매장 분석 JSON</h3><pre id="marketing-brief-json" class="json-output" aria-live="polite"></pre></section>
<p id="calendar-error" class="error" role="alert" aria-live="assertive"></p><p id="calendar-loading" class="loading" role="status" hidden>3개월 후보를 만드는 중입니다…</p><div class="actions"><button id="calendar-button" type="submit" disabled>정체성 확인 후 3개월 만들기</button></div></form></section>
<section id="calendar-section" class="card" aria-labelledby="calendar-title" hidden><h2 id="calendar-title" tabindex="-1">3개월 새소식 미리보기 <span class="scope">PREVIEW_ONLY</span></h2><div id="monthly-results" class="month-grid"></div></section>
<hr class="divider"><h2>확인된 자료를 직접 입력해 DRAFT 만들기</h2>
<ol class="steps" aria-label="진행 단계"><li class="active" aria-current="step">1단계<br>내용 입력</li><li>2단계<br>후보 선택</li><li>3단계<br>초안 확인</li></ol>
<section class="card" aria-labelledby="input-title"><h2 id="input-title">1단계: 내용 입력</h2><form id="generate-form">
<label for="material">자료</label><span id="material-help" class="helper">근거가 되는 원문을 붙여 넣으세요. 민감정보는 입력하지 마세요.</span><textarea id="material" name="material" required aria-describedby="material-help"></textarea>
<label for="facts">확인된 사실</label><span id="facts-help" class="helper">자료에 그대로 포함된 사실을 한 줄에 하나씩 입력하세요.</span><textarea id="facts" name="facts" required aria-describedby="facts-help"></textarea>
<label for="forbidden_terms">금지어</label><span id="forbidden-help" class="helper">사용하지 않을 표현을 쉼표 또는 줄바꿈으로 구분하세요.</span><textarea id="forbidden_terms" name="forbidden_terms" aria-describedby="forbidden-help"></textarea>
<p id="generate-error" class="error" role="alert" aria-live="assertive"></p><p id="generate-loading" class="loading" role="status" hidden>후보를 만드는 중입니다…</p><div class="actions"><button id="generate-button" type="submit">후보 3개 만들기</button></div>
</form></section>
<section id="candidate-section" class="card" aria-labelledby="candidate-title" hidden><h2 id="candidate-title" tabindex="-1">2단계: 후보 선택</h2><p class="helper">후보 하나를 선택한 뒤 초안으로 저장하세요.</p><div class="candidates" role="radiogroup" aria-label="초안 후보">
<label class="candidate"><input type="radio" name="candidate" value="candidate-1"><strong></strong><span></span></label>
<label class="candidate"><input type="radio" name="candidate" value="candidate-2"><strong></strong><span></span></label>
<label class="candidate"><input type="radio" name="candidate" value="candidate-3"><strong></strong><span></span></label>
</div><p id="select-error" class="error" role="alert" aria-live="assertive"></p><p id="select-loading" class="loading" role="status" hidden>초안을 저장하는 중입니다…</p><div class="actions"><button id="select-button" type="button" disabled>선택한 후보 저장</button></div></section>
<section id="result-section" class="card result" aria-labelledby="result-title" hidden><h2 id="result-title" tabindex="-1">3단계: 초안 확인</h2><p><span class="state" data-state>DRAFT</span></p><p class="label">제목</p><p data-title></p><p class="label">본문</p><p data-body></p><p class="notice">저장된 결과는 로컬 DRAFT이며 승인·예약·게시되지 않았습니다.</p></section>
</main><script>
'use strict';
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
let generationId=null, generationSequence=0, activeRequest=null, selectedSaved=false;
let identityPreview=null, previewBusy=false;
const reduceMotion=window.matchMedia('(prefers-reduced-motion: reduce)');
function setStep(step){$$('.steps li').forEach((item,index)=>{const current=index+1===step;item.classList.toggle('active',current);if(current)item.setAttribute('aria-current','step');else item.removeAttribute('aria-current')})}
function updateControls(){const selected=document.querySelector('input[name="candidate"]:checked');$('#generate-button').disabled=activeRequest!==null;$('#select-button').disabled=activeRequest!==null||selectedSaved||!generationId||!selected}
function setBusy(kind,on){$('#'+kind+'-loading').hidden=!on;updateControls()}
function reveal(section,title,step){section.hidden=false;setStep(step);title.focus({preventScroll:true});section.scrollIntoView({behavior:reduceMotion.matches?'auto':'smooth',block:'start'})}
function resetCandidates(){generationId=null;selectedSaved=false;$('#candidate-section').hidden=true;$('#result-section').hidden=true;$('#select-error').textContent='';$$('input[name="candidate"]').forEach(input=>{input.checked=false;input.disabled=false});$$('.candidate').forEach(card=>card.classList.remove('visible'));setStep(1);updateControls()}
async function post(path,payload){const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});let data;try{data=await response.json()}catch{throw new Error('서버 응답을 확인할 수 없습니다.')}if(!response.ok){const error=new Error(data.error||'요청을 처리하지 못했습니다.');error.status=response.status;throw error}return data}
function splitTerms(value){return [...new Set(value.split(/[,\n]/).map(item=>item.trim()).filter(Boolean))]}
function setPreviewBusy(kind,on){previewBusy=on;$('#research-button').disabled=on;$('#calendar-button').disabled=on||!identityPreview;$('#'+kind+'-loading').hidden=!on}
const ownerEditableFields=['#identity_name','#identity_category','#identity_description','#identity_address','#identity_offerings'];
function resetIdentityPreview(){identityPreview=null;$('#identity-section').hidden=true;$('#calendar-section').hidden=true;$('#calendar-error').textContent='';ownerEditableFields.forEach(selector=>{const input=$(selector);input.value='';input.readOnly=true});$('#identity_keywords').value='';$('#identity_tone').value='';$('#identity-source-note').textContent='아래 사실을 확인한 뒤에만 월별 미리보기를 만듭니다. 공개 ID는 내부 업체 ID로 사용하지 않습니다.';$('#source-claims-summary').textContent='확인된 공개 근거';$('#source-claims').replaceChildren();$('#identity-candidates').replaceChildren();$('#marketing-brief-json').textContent='';$('#monthly-results').replaceChildren();$('#calendar-button').disabled=true}
function showPreviewSection(section,title){section.hidden=false;title.focus({preventScroll:true});section.scrollIntoView({behavior:reduceMotion.matches?'auto':'smooth',block:'start'})}
function populateIdentity(data){identityPreview=data;const ownerConfirmation=data.status==='OWNER_CONFIRMATION_REQUIRED'||data.status==='OWNER_FACTS_NEEDS_CONFIRMATION';const hasOwnerFacts=data.status==='OWNER_FACTS_NEEDS_CONFIRMATION';$('#identity_name').value=data.display_name;$('#identity_category').value=data.category;$('#identity_description').value=data.description;$('#identity_address').value=data.address;$('#identity_offerings').value=data.offerings.join('\n');ownerEditableFields.forEach(selector=>{$(selector).readOnly=!ownerConfirmation});if(data.status==='OWNER_CONFIRMATION_REQUIRED'){$('#identity-source-note').textContent='URL에서 자동 확인하지 못했습니다. 매장명·업종·소개·주소·상품/서비스·키워드·문체를 한 번 확인해 입력해 주세요. URL과 Place ID는 변경할 수 없습니다.'}else if(hasOwnerFacts){$('#identity-source-note').textContent='이 Place ID에 저장된 로컬 매장정보를 불러왔습니다. 확인하거나 수정하면 새 revision으로 저장됩니다.'}else{$('#identity-source-note').textContent='아래 공개 사실을 확인한 뒤에만 월별 미리보기를 만듭니다. 공개 ID는 내부 업체 ID로 사용하지 않습니다.'}$('#source-claims-summary').textContent=ownerConfirmation?'사용자 확인 근거':'확인된 공개 근거';$('#identity_keywords').value=data.identity_keywords.join(', ');$('#identity_tone').value=data.tone;const claims=$('#source-claims');claims.replaceChildren();data.source_claims.forEach(claim=>{const item=document.createElement('li');item.textContent=claim.field+' · '+claim.text;claims.append(item)});if(!$('#start_month').value){const now=new Date();$('#start_month').value=now.getFullYear()+'-'+String(now.getMonth()+1).padStart(2,'0')}}
function renderIdentityCandidates(candidates){const list=$('#identity-candidates');list.replaceChildren();(candidates||[]).forEach(candidate=>{const item=document.createElement('li');const strong=document.createElement('strong');strong.textContent=candidate.text+' ';const small=document.createElement('small');small.textContent='('+candidate.char_count+'자 · '+candidate.angle+' · 근거: '+candidate.evidence.join(', ')+')';item.append(strong,small);list.append(item)})}
function renderMarketingBrief(brief){$('#marketing-brief-json').textContent=JSON.stringify(brief,null,2)}
function renderMonthlyCalendar(data){const results=$('#monthly-results');results.replaceChildren();data.months.forEach(month=>{const section=document.createElement('section');section.className='month';const heading=document.createElement('h3');heading.textContent=month.year_month+' · '+month.theme;section.append(heading);month.candidates.forEach(candidate=>{const card=document.createElement('article');card.className='preview-card';const style=document.createElement('span');style.className='style';style.textContent=candidate.style;const title=document.createElement('h3');title.textContent=candidate.title;const body=document.createElement('p');body.textContent=candidate.body;const facts=document.createElement('small');facts.textContent='근거 ID: '+candidate.facts_used.join(' / ');const checks=document.createElement('details');const summary=document.createElement('summary');summary.textContent='운영자 확인';const list=document.createElement('ul');candidate.operator_checks.forEach(check=>{const item=document.createElement('li');item.textContent=check;list.append(item)});checks.append(summary,list);card.append(style,title,body,facts,checks);section.append(card)});results.append(section)})}
$('#research-form').addEventListener('submit',async event=>{event.preventDefault();if(previewBusy)return;resetIdentityPreview();$('#research-error').textContent='';setPreviewBusy('research',true);try{const data=await post('/api/research',{url:$('#place_url').value.trim()});populateIdentity(data.identity);renderIdentityCandidates(data.identity_candidates);renderMarketingBrief(data.marketing_brief);showPreviewSection($('#identity-section'),$('#identity-title'))}catch(error){$('#research-error').textContent=error.message}finally{setPreviewBusy('research',false)}});
$('#identity-form').addEventListener('submit',async event=>{event.preventDefault();if(previewBusy||!identityPreview)return;$('#calendar-error').textContent='';setPreviewBusy('calendar',true);const identity={...identityPreview,display_name:$('#identity_name').value.trim(),category:$('#identity_category').value.trim(),description:$('#identity_description').value.trim(),address:$('#identity_address').value.trim(),offerings:splitTerms($('#identity_offerings').value),identity_keywords:splitTerms($('#identity_keywords').value),tone:$('#identity_tone').value.trim(),confirmed:true};try{const data=await post('/api/calendar',{identity,start_month:$('#start_month').value,forbidden_terms:splitTerms($('#monthly_forbidden_terms').value)});renderMonthlyCalendar(data);showPreviewSection($('#calendar-section'),$('#calendar-title'))}catch(error){$('#calendar-error').textContent=error.message}finally{setPreviewBusy('calendar',false)}});
$('#generate-form').addEventListener('submit',async event=>{event.preventDefault();if(activeRequest!==null)return;const sequence=++generationSequence;resetCandidates();$('#generate-error').textContent='';activeRequest='generate';setBusy('generate',true);try{const data=await post('/api/generate',{material:$('#material').value,facts:$('#facts').value,forbidden_terms:$('#forbidden_terms').value});if(sequence!==generationSequence)return;if(!Array.isArray(data.candidates)||data.candidates.length!==3)throw new Error('후보 3개를 받지 못했습니다.');generationId=data.generation_id;const cards=$$('.candidate');data.candidates.forEach((item,index)=>{const card=cards[index];card.querySelector('input').value=item.candidate_id;card.querySelector('input').checked=false;card.querySelector('strong').textContent=item.title;card.querySelector('span').textContent=item.body;card.classList.add('visible')});reveal($('#candidate-section'),$('#candidate-title'),2)}catch(error){if(sequence===generationSequence)$('#generate-error').textContent=error.message}finally{if(sequence===generationSequence){activeRequest=null;setBusy('generate',false)}}});
$$('input[name="candidate"]').forEach(input=>input.addEventListener('change',updateControls));
$('#select-button').addEventListener('click',async()=>{if(activeRequest!==null||selectedSaved)return;const selected=document.querySelector('input[name="candidate"]:checked');if(!selected||!generationId)return;const sequence=generationSequence;$('#select-error').textContent='';activeRequest='select';setBusy('select',true);try{const data=await post('/api/select',{generation_id:generationId,candidate_id:selected.value});if(sequence!==generationSequence)return;selectedSaved=true;$$('input[name="candidate"]').forEach(input=>input.disabled=true);$('[data-state]').textContent=data.state;$('[data-title]').textContent=data.title;$('[data-body]').textContent=data.body;reveal($('#result-section'),$('#result-title'),3)}catch(error){if(sequence===generationSequence){if(error.status===409){selectedSaved=true;$$('input[name="candidate"]').forEach(input=>input.disabled=true);$('#select-error').textContent='이미 저장된 초안입니다. 새 초안을 만들려면 후보를 다시 생성하세요.'}else $('#select-error').textContent=error.message}}finally{if(sequence===generationSequence){activeRequest=null;setBusy('select',false)}}});
updateControls();
</script></body></html>'''.encode("utf-8")

_HTML = r'''<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>월간 새소식 스튜디오</title>
<style>
:root{color-scheme:light;--green:#10B981;--green-dark:#047857;--mint:#EAFBF3;--ink:#10231C;--muted:#64746D;--line:#DCE8E2;--card:#FFFFFF;--soft:#F4FBF7;--danger:#B91C1C;--dark:#0D2A20}
*{box-sizing:border-box}body{margin:0;background:linear-gradient(180deg,#F7FCF9 0,#EFF8F2 420px,#F8FAFC 100%);color:var(--ink);font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}main{width:min(100% - 32px,1180px);margin:0 auto 56px}.topbar{display:flex;align-items:center;justify-content:space-between;padding:18px 0}.brand{display:flex;gap:12px;align-items:center}.logo{display:grid;place-items:center;width:36px;height:36px;border-radius:11px;background:var(--green);color:#fff;font-weight:900}.eyebrow{display:block;color:var(--green-dark);font-size:.72rem;font-weight:900;letter-spacing:.08em}.brand-title{font-size:1.1rem;font-weight:900}.pill{display:inline-flex;gap:8px;align-items:center;border-radius:999px;background:#E8F8F0;color:#047857;padding:8px 14px;font-weight:800;font-size:.86rem}.hero{display:grid;grid-template-columns:minmax(0,1fr) 360px;gap:32px;align-items:end;padding:64px 0 36px}.hero small{color:var(--green-dark);font-weight:900;letter-spacing:.08em}.hero h1{font-size:clamp(2.4rem,6vw,4.4rem);line-height:1.05;margin:14px 0 18px;letter-spacing:-.06em}.hero p{max-width:680px;color:var(--muted);font-weight:650}.stats{display:grid;grid-template-columns:repeat(3,1fr);background:rgba(255,255,255,.9);border:1px solid #EEF3F0;border-radius:20px;box-shadow:0 18px 40px rgb(15 42 32/.08);overflow:hidden}.stat{padding:22px;text-align:center}.stat+.stat{border-left:1px solid #EEF3F0}.stat b{display:block;color:var(--green-dark);font-size:2rem}.stat span{font-size:.82rem;color:#6B7A73;font-weight:800}.progress{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:4px 0 28px}.progress li{position:relative;display:flex;align-items:center;gap:10px;list-style:none;color:#99A7A0;font-weight:900}.progress li::after{content:"";height:1px;background:#DDEBE4;flex:1}.progress li:last-child::after{display:none}.progress b{display:grid;place-items:center;width:32px;height:32px;border-radius:50%;background:#E7EEE9;color:#8BA097}.progress .active{color:var(--ink)}.progress .active b{background:var(--green);color:#fff}.workspace{display:grid;grid-template-columns:minmax(0,1fr) 260px;gap:24px;align-items:start}.card{background:var(--card);border:1px solid var(--line);border-radius:22px;padding:28px;box-shadow:0 18px 50px rgb(15 42 32/.06);margin-bottom:22px}.section-kicker{color:var(--green-dark);font-size:.78rem;font-weight:1000;letter-spacing:.08em}.card h2{margin:6px 0 8px;font-size:1.55rem;letter-spacing:-.03em}.helper{color:var(--muted);font-weight:650;font-size:.93rem}.url-row{display:grid;grid-template-columns:minmax(0,1fr) 170px;gap:12px;margin-top:22px}.input-shell{display:flex;align-items:center;gap:10px;background:#F9FCFA;border:1px solid var(--line);border-radius:14px;padding:0 14px}.input-shell span{color:#7D9087}input,textarea,select{width:100%;border:1px solid var(--line);border-radius:12px;background:#FBFEFC;color:var(--ink);font:inherit;padding:13px 14px}textarea{min-height:96px;resize:vertical}.input-shell input{border:0;background:transparent;padding:15px 0}button{min-height:48px;border:0;border-radius:14px;padding:12px 18px;background:var(--green);color:#062117;font:900 1rem/1.4 inherit;cursor:pointer;box-shadow:0 12px 28px rgb(16 185 129/.22);transition:background-color 180ms,transform 180ms}button:hover{background:#34D399}button:disabled{opacity:.55;cursor:not-allowed;box-shadow:none}button:active:not(:disabled){transform:translateY(1px)}:focus-visible{outline:3px solid #F59E0B;outline-offset:3px}.error{min-height:24px;color:var(--danger);font-weight:800}.loading{color:var(--green-dark);font-weight:900}.notice{padding:14px 16px;border:1px solid #BFEAD7;border-radius:14px;background:#F0FCF6;font-weight:800;color:#285245}.store-card{display:grid;grid-template-columns:112px minmax(0,1fr);gap:20px;padding:20px;border:1px solid #ECF3EF;border-radius:18px;background:#FCFEFD}.store-thumb{position:relative;display:grid;place-items:center;width:112px;height:112px;border-radius:18px;overflow:hidden;background:linear-gradient(135deg,#D1FAE5,#0F766E);color:#fff;font-size:2.2rem;font-weight:1000}.store-thumb img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.store-thumb span{z-index:1}.store-meta{min-width:0}.store-meta h3{font-size:1.8rem;margin:6px 0 8px;letter-spacing:-.04em}.store-meta p{margin:0;color:#5B6B63}.review-line{display:flex;flex-wrap:wrap;gap:14px;margin-top:10px;font-weight:850;color:#31463D}.tag{display:inline-flex;align-items:center;border-radius:999px;padding:6px 10px;background:#EAFBF3;color:#047857;font-weight:900;font-size:.8rem}.identity-grid{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-top:18px}.analysis-card{border:1px solid #ECF3EF;border-radius:18px;padding:20px;background:#fff}.analysis-card h3{display:flex;justify-content:space-between;gap:12px;margin:0 0 12px;font-size:1rem}.analysis-card h3 span{color:var(--green-dark);font-size:.78rem;letter-spacing:.08em}.one-line-box{border:1px solid var(--line);border-radius:14px;background:#FCFEFD;padding:16px;font-size:1.1rem;font-weight:950}.chips{display:flex;flex-wrap:wrap;gap:8px}.chip{display:inline-flex;border-radius:999px;background:#EFFAF4;padding:8px 10px;color:#245342;font-weight:850}.evidence-list{display:grid;gap:8px}.evidence-row{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid #EEF3F0;padding:8px 0}.evidence-row b{color:var(--green-dark)}.voice-panel{margin-top:20px;border-radius:22px;background:var(--dark);color:#F2FFF8;padding:24px}.voice-panel .section-kicker{color:#34D399}.voice-panel h3{font-size:1.45rem;margin:4px 0 18px}.voice-grid{display:grid;grid-template-columns:1fr 220px;gap:14px}.voice-panel input,.voice-panel textarea,.voice-panel select{background:#1C3A2F;border-color:#2E5B49;color:#F2FFF8}.voice-panel input::placeholder,.voice-panel textarea::placeholder{color:#9BB9AC}.voice-button{width:100%;margin-top:14px;background:#5EE0A3;color:#072116}.muted-action{background:#E6F8EF;color:#047857;box-shadow:none}.sidebar{display:grid;gap:16px}.side-card{background:rgba(255,255,255,.92);border:1px solid #EEF3F0;border-radius:18px;padding:20px;box-shadow:0 12px 34px rgb(15 42 32/.06)}.side-card.dark{background:var(--dark);color:#F2FFF8}.side-card h3{margin:0 0 12px}.side-list{display:grid;gap:10px;padding:0;margin:0;list-style:none}.side-list li{display:flex;gap:8px;align-items:start}.scope{display:inline-block;padding:4px 8px;border-radius:999px;background:#FEF3C7;color:#92400E;font-weight:900}.month-grid{display:grid;gap:16px}.month{border-top:1px solid var(--line);padding-top:16px}.preview-card{border:1px solid var(--line);border-radius:10px;padding:16px;margin-top:12px}.preview-card p{white-space:pre-wrap}.preview-card small{display:block;overflow-wrap:anywhere}.style{font-size:.8rem;font-weight:900;letter-spacing:.04em;color:#047857}.divider{margin:44px 0 24px;border:0;border-top:1px solid var(--line)}.steps{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;padding:0;margin:18px 0;list-style:none}.steps li{padding:8px;text-align:center;border-bottom:3px solid var(--line);font-weight:800}.steps .active{border-color:var(--green);color:var(--green-dark)}.candidates{display:grid;gap:16px}.candidate{display:none;position:relative;border:2px solid var(--line);border-radius:12px;padding:16px 16px 16px 52px;cursor:pointer;min-height:88px}.candidate.visible{display:block}.candidate:has(input:checked){border-color:var(--green);background:#EFFAF4}.candidate input{position:absolute;left:16px;top:20px;width:24px;height:24px;accent-color:var(--green)}.candidate strong,.candidate span{display:block}.candidate span{margin-top:4px;white-space:pre-wrap}.result{border-left:4px solid var(--green)}.result [data-body]{white-space:pre-wrap}.state{display:inline-block;padding:4px 8px;border-radius:999px;background:#DCFCE7;color:#047857;font-weight:900}.actions{display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end;margin-top:16px}.sr-only{position:absolute!important;width:1px!important;height:1px!important;overflow:hidden!important;clip:rect(1px,1px,1px,1px)!important;white-space:nowrap!important}.json-output{white-space:pre-wrap;overflow-wrap:anywhere;background:#0F172A;color:#E2E8F0;border-radius:10px;padding:16px;font-size:.85rem}
[hidden]{display:none!important}@media(max-width:900px){.hero,.workspace{grid-template-columns:1fr}.sidebar{grid-template-columns:1fr 1fr}.url-row,.identity-grid,.voice-grid{grid-template-columns:1fr}}@media(max-width:560px){main{width:min(100% - 24px,1180px)}.topbar,.review-line{align-items:flex-start}.topbar{gap:12px;flex-direction:column}.hero{padding-top:32px}.card{padding:18px}.store-card{grid-template-columns:1fr}.store-thumb{width:100%;height:180px}.sidebar{grid-template-columns:1fr}.progress{font-size:.82rem}.actions button,.url-row button{width:100%}}@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
</style>
</head>
<body><main>
<header class="topbar"><div class="brand"><div class="logo">N</div><div><span class="eyebrow">NAVER PLACE DRAFT WORKSPACE</span><span class="brand-title">월간 새소식 스튜디오</span></div></div><div class="pill">● 초안 전용 · 승인·예약·게시하지 않습니다</div></header>
<section class="hero"><div><small>사업장을 3단계 자동화</small><h1>주소 하나로 매장다운<br>한 달 한 편을 준비합니다.</h1><p>네이버 플레이스의 공개 정보를 읽고, 매장의 실제 메뉴와 고객이 남긴 키워드를 근거로 새소식 초안의 정체성을 먼저 정리합니다. 확인되지 않은 할인과 이벤트는 쓰지 않습니다.</p></div><div class="stats" aria-label="작업 상태"><div class="stat"><b>0</b><span>로그인 정보 저장</span></div><div class="stat"><b>12</b><span>월별 초안 목표</span></div><div class="stat"><b>3</b><span>사실·말투 QA</span></div></div></section>
<ol class="progress" aria-label="진행 단계"><li class="active"><b>1</b><span>주소 넣기<br><small>네이버 URL 한 개</small></span></li><li><b>2</b><span>정체성 확인<br><small>사실과 말투 확인</small></span></li><li><b>3</b><span>12개월 초안<br><small>수동·승인·작성</small></span></li></ol>
<div class="workspace"><div>
<section class="card" aria-labelledby="research-title"><span class="section-kicker">STEP 1</span><h2 id="research-title">네이버 플레이스 주소를 붙여넣어 주세요</h2><p class="helper">공개 확인용 정보만 읽습니다. 로그인하거나 새소식을 등록하지 않습니다. 매번 HAR 파일을 첨부하지 않습니다.</p><form id="research-form"><label class="sr-only" for="place_url">네이버 플레이스 URL</label><div class="url-row"><div class="input-shell"><span>⌕</span><input id="place_url" name="place_url" type="url" required autocomplete="url" placeholder="https://map.naver.com/p/entry/place/1234567890"></div><button id="research-button" type="submit">매장정보 조사</button></div><p id="research-error" class="error" role="alert" aria-live="assertive"></p><p id="research-loading" class="loading" role="status" hidden>매장 정보를 확인하는 중입니다…</p></form><p class="notice">현재 공식 자동 수집이 확인된 범위에서만 동작합니다. 로그인·쿠키·세션은 쓰지 않습니다.</p></section>
<section id="identity-section" class="card" aria-labelledby="identity-title" hidden><span class="section-kicker">STEP 2</span><h2 id="identity-title" tabindex="-1">매장 정체성을 먼저 확인합니다</h2><p id="identity-source-note" class="helper">매장 정보와 고객 키워드를 검토한 뒤 12개월 초안의 방향을 정합니다. 공개 ID는 내부 업체 ID로 사용하지 않습니다.</p><form id="identity-form"><div class="store-card"><div id="store-thumbnail" class="store-thumb" aria-label="매장 썸네일"><img id="store-thumbnail-img" alt="매장 썸네일" hidden><span id="store-thumbnail-initial">N</span></div><div class="store-meta"><span id="store-category-pill" class="tag">업종 확인 전</span><h3 id="store-name">상호명 확인 전</h3><p id="store-address">주소 확인 전</p><div class="review-line"><span>방문자리뷰 <b id="visitor-review-count">-</b></span><span>블로그리뷰 <b id="blog-review-count">-</b></span></div></div></div><input id="identity_name" type="hidden"><input id="identity_category" type="hidden"><textarea id="identity_offerings" hidden></textarea><input id="identity_keywords" type="hidden"><div class="analysis-card" style="margin-top:18px"><h3><span>01 한 줄 정체성</span><small id="one-line-char-count">0자</small></h3><div id="one-line-identity" class="one-line-box">주소를 조사하면 자동으로 채워집니다.</div></div><div class="identity-grid"><section class="analysis-card" aria-labelledby="representative-title"><h3 id="representative-title"><span>02 대표 항목</span></h3><div id="representative-items" class="chips"></div></section><section class="analysis-card" aria-labelledby="evidence-title"><h3 id="evidence-title"><span>03 고객이 남긴 증거</span></h3><div id="customer-evidence" class="evidence-list"></div></section><section class="analysis-card" aria-labelledby="visit-title"><h3 id="visit-title"><span>04 편의·방문 상황</span></h3><div id="visit-context" class="chips"></div></section><section class="analysis-card" aria-labelledby="source-title"><h3 id="source-title"><span>05 확인이 필요한 추론</span></h3><ul id="source-claims"></ul></section></div><section class="voice-panel" aria-labelledby="voice-title"><span class="section-kicker">VOICE</span><h3 id="voice-title">이 매장은 어떤 말투로 이야기할까요?</h3><div class="voice-grid"><div><label for="owner_voice">사장님 말투</label><select id="owner_voice"><option>친근한 매장 소식형</option><option>차분한 전문가형</option><option>활기찬 이벤트형</option><option>담백한 안내형</option></select></div><div><label for="publish_year">발행 연도</label><input id="publish_year" inputmode="numeric" value="2026"></div></div><label for="identity_tone">정체성을 나타내는 말투</label><input id="identity_tone" required placeholder="예: 담백하고 친근하게"><label for="monthly_forbidden_terms">추가로 쓰지 않을 표현</label><textarea id="monthly_forbidden_terms" placeholder="쉼표로 구분 · 예: 최저가할인, 기적의, 무조건">최고, 무조건, 전문가가 인정한</textarea><button id="calendar-button" class="voice-button" type="button" disabled>이 정체성으로 12개월 초안 만들기 ✨</button><p id="calendar-error" class="error" role="alert" aria-live="assertive"></p><p id="calendar-loading" class="loading" role="status" hidden>12개월 초안 기능을 준비하는 중입니다…</p></section></form></section>
<section id="calendar-section" class="card" aria-labelledby="calendar-title" hidden><h2 id="calendar-title" tabindex="-1">새소식 미리보기 <span class="scope">PREVIEW_ONLY</span></h2><div id="monthly-results" class="month-grid"></div></section>
<hr class="divider"><h2>확인된 자료를 직접 입력해 DRAFT 만들기</h2><ol class="steps" aria-label="진행 단계"><li class="active" aria-current="step">1단계<br>내용 입력</li><li>2단계<br>후보 선택</li><li>3단계<br>초안 확인</li></ol><section class="card" aria-labelledby="input-title"><h2 id="input-title">1단계: 내용 입력</h2><form id="generate-form"><label for="material">자료</label><span id="material-help" class="helper">근거가 되는 원문을 붙여 넣으세요. 민감정보는 입력하지 마세요.</span><textarea id="material" name="material" required aria-describedby="material-help"></textarea><label for="facts">확인된 사실</label><span id="facts-help" class="helper">자료에 그대로 포함된 사실을 한 줄에 하나씩 입력하세요.</span><textarea id="facts" name="facts" required aria-describedby="facts-help"></textarea><label for="forbidden_terms">금지어</label><span id="forbidden-help" class="helper">사용하지 않을 표현을 쉼표 또는 줄바꿈으로 구분하세요.</span><textarea id="forbidden_terms" name="forbidden_terms" aria-describedby="forbidden-help"></textarea><p id="generate-error" class="error" role="alert" aria-live="assertive"></p><p id="generate-loading" class="loading" role="status" hidden>후보를 만드는 중입니다…</p><div class="actions"><button id="generate-button" type="submit">후보 3개 만들기</button></div></form></section><section id="candidate-section" class="card" aria-labelledby="candidate-title" hidden><h2 id="candidate-title" tabindex="-1">2단계: 후보 선택</h2><p class="helper">후보 하나를 선택한 뒤 초안으로 저장하세요.</p><div class="candidates" role="radiogroup" aria-label="초안 후보"><label class="candidate"><input type="radio" name="candidate" value="candidate-1"><strong></strong><span></span></label><label class="candidate"><input type="radio" name="candidate" value="candidate-2"><strong></strong><span></span></label><label class="candidate"><input type="radio" name="candidate" value="candidate-3"><strong></strong><span></span></label></div><p id="select-error" class="error" role="alert" aria-live="assertive"></p><p id="select-loading" class="loading" role="status" hidden>초안을 저장하는 중입니다…</p><div class="actions"><button id="select-button" type="button" disabled>선택한 후보 저장</button></div></section><section id="result-section" class="card result" aria-labelledby="result-title" hidden><h2 id="result-title" tabindex="-1">3단계: 초안 확인</h2><p><span class="state" data-state>DRAFT</span></p><p class="label">제목</p><p data-title></p><p class="label">본문</p><p data-body></p><p class="notice">저장된 결과는 로컬 DRAFT이며 승인·예약·게시되지 않았습니다.</p></section>
</div><aside class="sidebar" aria-label="보조 정보"><section class="side-card"><h3>저장한 매장</h3><ul class="side-list"><li><span class="tag">1</span><span>URL을 조사하면 이곳에 현재 매장이 표시됩니다.</span></li></ul></section><section class="side-card dark"><h3>글쓰기 원칙</h3><p><strong>사람처럼 쓰되,<br>사실 밖으로 나가지 않습니다.</strong></p><ol class="side-list"><li><b>1</b><span>실제 공개 근거만 사용</span></li><li><b>2</b><span>과장·확정 표현 차단</span></li><li><b>3</b><span>발행 전 사람 확인</span></li></ol></section><section class="side-card"><h3>스마트플레이스 규격</h3><ul class="side-list"><li>제목 5~40자</li><li>본문 10~1,000자</li><li>이미지 최대 5장 — 현재 미사용</li><li>초안은 PREVIEW_ONLY</li></ul></section></aside></div>
</main><script>
'use strict';
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
let generationId=null, generationSequence=0, activeRequest=null, selectedSaved=false;
let identityPreview=null, previewBusy=false;
const reduceMotion=window.matchMedia('(prefers-reduced-motion: reduce)');
function setStep(step){$$('.steps li').forEach((item,index)=>{const current=index+1===step;item.classList.toggle('active',current);if(current)item.setAttribute('aria-current','step');else item.removeAttribute('aria-current')})}
function updateControls(){const selected=document.querySelector('input[name="candidate"]:checked');$('#generate-button').disabled=activeRequest!==null;$('#select-button').disabled=activeRequest!==null||selectedSaved||!generationId||!selected}
function setBusy(kind,on){$('#'+kind+'-loading').hidden=!on;updateControls()}
function reveal(section,title,step){section.hidden=false;setStep(step);title.focus({preventScroll:true});section.scrollIntoView({behavior:reduceMotion.matches?'auto':'smooth',block:'start'})}
function resetCandidates(){generationId=null;selectedSaved=false;$('#candidate-section').hidden=true;$('#result-section').hidden=true;$('#select-error').textContent='';$$('input[name="candidate"]').forEach(input=>{input.checked=false;input.disabled=false});$$('.candidate').forEach(card=>card.classList.remove('visible'));setStep(1);updateControls()}
async function post(path,payload){const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});let data;try{data=await response.json()}catch{throw new Error('서버 응답을 확인할 수 없습니다.')}if(!response.ok){const error=new Error(data.error||'요청을 처리하지 못했습니다.');error.status=response.status;throw error}return data}
function splitTerms(value){return [...new Set(value.split(/[,\n]/).map(item=>item.trim()).filter(Boolean))]}
function setPreviewBusy(kind,on){previewBusy=on;$('#research-button').disabled=on;$('#calendar-button').disabled=on||!identityPreview;$('#'+kind+'-loading').hidden=!on}
const ownerEditableFields=['#identity_name','#identity_category','#identity_offerings'];
function formatCount(value){return Number.isInteger(value)&&value>=0?value.toLocaleString('ko-KR'):'확인 전'}
function isSafeThumbnailUrl(value){try{const url=new URL(value);return url.protocol==='https:'&&((url.hostname==='search.pstatic.net'&&url.pathname==='/common/')||url.hostname==='ldb-phinf.pstatic.net')}catch{return false}}
function setChips(container,items,emptyText){container.replaceChildren();const values=(items||[]).filter(Boolean);if(!values.length){const empty=document.createElement('span');empty.className='helper';empty.textContent=emptyText;container.append(empty);return}values.slice(0,20).forEach(value=>{const chip=document.createElement('span');chip.className='chip';chip.textContent=value;container.append(chip)})}
function resetIdentityPreview(){identityPreview=null;$('#identity-section').hidden=true;$('#calendar-section').hidden=true;$('#calendar-error').textContent='';ownerEditableFields.forEach(selector=>{const input=$(selector);input.value=''});$('#identity_keywords').value='';$('#identity_tone').value='';$('#owner_voice').value='친근한 매장 소식형';$('#store-name').textContent='상호명 확인 전';$('#store-address').textContent='주소 확인 전';$('#store-category-pill').textContent='업종 확인 전';$('#visitor-review-count').textContent='-';$('#blog-review-count').textContent='-';$('#one-line-identity').textContent='주소를 조사하면 자동으로 채워집니다.';$('#one-line-char-count').textContent='0자';$('#source-claims').replaceChildren();setChips($('#representative-items'),[], '대표 항목 확인 전');$('#customer-evidence').replaceChildren();setChips($('#visit-context'),[], '편의 정보 확인 전');const image=$('#store-thumbnail-img');image.hidden=true;image.removeAttribute('src');$('#store-thumbnail-initial').hidden=false;$('#store-thumbnail-initial').textContent='N';$('#monthly-results').replaceChildren();$('#calendar-button').disabled=true}
function showPreviewSection(section,title){section.hidden=false;title.focus({preventScroll:true});section.scrollIntoView({behavior:reduceMotion.matches?'auto':'smooth',block:'start'})}
function populateIdentity(data){identityPreview=data;const ownerConfirmation=data.status==='OWNER_CONFIRMATION_REQUIRED'||data.status==='OWNER_FACTS_NEEDS_CONFIRMATION';const hasOwnerFacts=data.status==='OWNER_FACTS_NEEDS_CONFIRMATION';$('#identity_name').value=data.display_name||'';$('#identity_category').value=data.category||'';$('#identity_offerings').value=(data.offerings||[]).join('\n');$('#identity_keywords').value=(data.identity_keywords||[]).join(', ');$('#identity_tone').value=data.tone||'담백하고 친근하게';$('#store-name').textContent=data.display_name||'상호명 확인 필요';$('#store-address').textContent=data.address||'주소 확인 필요';$('#store-category-pill').textContent=data.category||'업종 확인 필요';$('#visitor-review-count').textContent=formatCount(data.visitor_review_count);$('#blog-review-count').textContent=formatCount(data.blog_review_count);const initial=(data.display_name||'N').trim().slice(0,1)||'N';$('#store-thumbnail-initial').textContent=initial;if(isSafeThumbnailUrl(data.thumbnail_url||'')){const image=$('#store-thumbnail-img');image.src=data.thumbnail_url;image.hidden=false;$('#store-thumbnail-initial').hidden=true}else{$('#store-thumbnail-img').hidden=true;$('#store-thumbnail-initial').hidden=false}if(data.status==='OWNER_CONFIRMATION_REQUIRED'){$('#identity-source-note').textContent='URL에서 자동 확인하지 못했습니다. 상호명·업종·대표 항목·말투를 확인한 뒤 다음 단계에서 12개월 초안을 연결합니다.'}else if(hasOwnerFacts){$('#identity-source-note').textContent='이 Place ID에 저장된 로컬 매장정보를 불러왔습니다. 현재 화면에서 말투와 금지 표현을 확인하세요.'}else{$('#identity-source-note').textContent='공개 정보와 등록된 템플릿 응답을 바탕으로 정체성을 정리했습니다. 발행 전에는 반드시 사람이 확인해야 합니다.'}if(!$('#publish_year').value){$('#publish_year').value=String(new Date().getFullYear())}}
function renderMarketingBrief(brief,candidates){const oneLine=(brief&&brief.one_line_identity&&brief.one_line_identity.text)||((candidates||[])[0]&&(candidates||[])[0].text)||'알 수 없음';$('#one-line-identity').textContent=oneLine;$('#one-line-char-count').textContent=String(oneLine.length)+'자';let representative=(brief&&brief.representative_items&&brief.representative_items.items||[]).map(item=>item.name).filter(Boolean);if(!representative.length&&identityPreview){representative=(identityPreview.offerings&&identityPreview.offerings.length?identityPreview.offerings:[identityPreview.category]).filter(Boolean)}setChips($('#representative-items'),representative,'대표 항목 확인 전');const evidence=$('#customer-evidence');evidence.replaceChildren();const reviews=(brief&&brief.customer_evidence&&brief.customer_evidence.keyword_reviews)||[];const aggregateReviews=[['방문자리뷰',identityPreview&&identityPreview.visitor_review_count],['블로그리뷰',identityPreview&&identityPreview.blog_review_count]].filter(item=>Number.isInteger(item[1])&&item[1]>=0);const addEvidenceRow=(label,value)=>{const row=document.createElement('div');row.className='evidence-row';const name=document.createElement('span');name.textContent=label;const count=document.createElement('b');count.textContent=formatCount(value);row.append(name,count);evidence.append(row)};if(!reviews.length&&!aggregateReviews.length){const empty=document.createElement('p');empty.className='helper';empty.textContent='고객 키워드 확인 전';evidence.append(empty)}else{reviews.slice(0,8).forEach(review=>addEvidenceRow(review.keyword,review.count));aggregateReviews.forEach(item=>addEvidenceRow(item[0],item[1]))}const amenities=(brief&&brief.visit_context&&brief.visit_context.amenities)||[];setChips($('#visit-context'),amenities,'편의 정보 확인 전');const inferences=(brief&&brief.marketing_inferences_to_verify&&brief.marketing_inferences_to_verify.items)||[];const list=$('#source-claims');list.replaceChildren();inferences.slice(0,3).forEach(item=>{const li=document.createElement('li');li.textContent=item.text+' · '+item.reason;list.append(li)})}
function collectConfirmedIdentity(){return {...identityPreview,display_name:$('#identity_name').value.trim(),category:$('#identity_category').value.trim(),description:identityPreview.description||'',address:identityPreview.address||'',offerings:splitTerms($('#identity_offerings').value),identity_keywords:splitTerms($('#identity_keywords').value),tone:$('#identity_tone').value.trim(),confirmed:true}}
function renderMonthlyCalendar(data){const results=$('#monthly-results');results.replaceChildren();data.months.forEach(month=>{const section=document.createElement('section');section.className='month';const heading=document.createElement('h3');heading.textContent=month.year_month+' · '+month.theme;section.append(heading);month.candidates.forEach(candidate=>{const card=document.createElement('article');card.className='preview-card';const style=document.createElement('span');style.className='style';style.textContent=candidate.style;const title=document.createElement('h3');title.textContent=candidate.title;const body=document.createElement('p');body.textContent=candidate.body;const facts=document.createElement('small');facts.textContent='근거 ID: '+candidate.facts_used.join(' / ');const checks=document.createElement('details');const summary=document.createElement('summary');summary.textContent='운영자 확인';const list=document.createElement('ul');candidate.operator_checks.forEach(check=>{const item=document.createElement('li');item.textContent=check;list.append(item)});checks.append(summary,list);card.append(style,title,body,facts,checks);section.append(card)});results.append(section)})}
$('#research-form').addEventListener('submit',async event=>{event.preventDefault();if(previewBusy)return;resetIdentityPreview();$('#research-error').textContent='';setPreviewBusy('research',true);try{const data=await post('/api/research',{url:$('#place_url').value.trim()});populateIdentity(data.identity);renderMarketingBrief(data.marketing_brief,data.identity_candidates);showPreviewSection($('#identity-section'),$('#identity-title'))}catch(error){$('#research-error').textContent=error.message}finally{setPreviewBusy('research',false)}});
$('#calendar-button').addEventListener('click',()=>{if(!identityPreview)return;collectConfirmedIdentity();$('#calendar-error').textContent='12개월 초안 생성은 다음 단계에서 연결됩니다. 지금은 매장 정체성 확인 화면까지만 저장 없이 미리 봅니다.'});
$('#generate-form').addEventListener('submit',async event=>{event.preventDefault();if(activeRequest!==null)return;const sequence=++generationSequence;resetCandidates();$('#generate-error').textContent='';activeRequest='generate';setBusy('generate',true);try{const data=await post('/api/generate',{material:$('#material').value,facts:$('#facts').value,forbidden_terms:$('#forbidden_terms').value});if(sequence!==generationSequence)return;if(!Array.isArray(data.candidates)||data.candidates.length!==3)throw new Error('후보 3개를 받지 못했습니다.');generationId=data.generation_id;const cards=$$('.candidate');data.candidates.forEach((item,index)=>{const card=cards[index];card.querySelector('input').value=item.candidate_id;card.querySelector('input').checked=false;card.querySelector('strong').textContent=item.title;card.querySelector('span').textContent=item.body;card.classList.add('visible')});reveal($('#candidate-section'),$('#candidate-title'),2)}catch(error){if(sequence===generationSequence)$('#generate-error').textContent=error.message}finally{if(sequence===generationSequence){activeRequest=null;setBusy('generate',false)}}});
$$('input[name="candidate"]').forEach(input=>input.addEventListener('change',updateControls));
$('#select-button').addEventListener('click',async()=>{if(activeRequest!==null||selectedSaved)return;const selected=document.querySelector('input[name="candidate"]:checked');if(!selected||!generationId)return;const sequence=generationSequence;$('#select-error').textContent='';activeRequest='select';setBusy('select',true);try{const data=await post('/api/select',{generation_id:generationId,candidate_id:selected.value});if(sequence!==generationSequence)return;selectedSaved=true;$$('input[name="candidate"]').forEach(input=>input.disabled=true);$('[data-state]').textContent=data.state;$('[data-title]').textContent=data.title;$('[data-body]').textContent=data.body;reveal($('#result-section'),$('#result-title'),3)}catch(error){if(sequence===generationSequence){if(error.status===409){selectedSaved=true;$$('input[name="candidate"]').forEach(input=>input.disabled=true);$('#select-error').textContent='이미 저장된 초안입니다. 새 초안을 만들려면 후보를 다시 생성하세요.'}else $('#select-error').textContent=error.message}}finally{if(sequence===generationSequence){activeRequest=null;setBusy('select',false)}}});
updateControls();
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
        if self.path != "/":
            self._json_error(404, "요청한 경로를 찾을 수 없습니다.")
            return
        self._send(200, _HTML, "text/html; charset=utf-8")

    def do_POST(self) -> None:
        if not self._trusted_request():
            return
        if self.path not in ("/api/research", "/api/calendar", "/api/generate", "/api/select"):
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
        except InvalidTransitionError:
            self._json_error(409, "이미 선택이 완료된 후보입니다.")
            return
        except (TypeError, ValueError, KeyError):
            self._json_error(400, "입력값을 확인해 주세요.")
            return
        except Exception:
            self._json_error(500, "초안을 처리하지 못했습니다.")
            return
        self._json(200, result)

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
        if origin_values not in ([], [f"http://{expected_host}"]):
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
        immutable_keys = _IMMUTABLE_IDENTITY_KEYS - editable_keys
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
                "reason": f"대표 항목으로 {names}가 확인됨",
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
                "reason": f"{top['keyword']} 키워드가 {count}회 확인됨",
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
                "reason": f"업종 값으로 {category}가 확인됨",
                "confidence": "low",
                "needs_confirmation": True,
            }
        )
    brief = _string_value(identity, "ai_briefing")
    if len(inferences) < 3 and brief:
        inferences.append(
            {
                "text": "AI 브리핑 요약을 고객용 표현으로 다듬을 수 있음",
                "reason": "AI 브리핑 데이터가 확인됨",
                "confidence": "low",
                "needs_confirmation": True,
            }
        )
    return inferences[:3]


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
) -> ThreadingHTTPServer:
    repository = Repository(Path(db_path))
    repository.initialize()
    server = LocalThreadingHTTPServer((HOST, port), WebUiHandler)
    server.repository = repository  # type: ignore[attr-defined]
    server.service = DraftGenerationService(repository, TemplateCandidateGenerator())  # type: ignore[attr-defined]
    runtime = api_runtime if api_runtime is not None else load_default_registered_runtime()
    server.research_service = research_service or StoreResearchService(api_runtime=runtime)  # type: ignore[attr-defined]
    server.calendar_generator = calendar_generator or MonthlyPreviewGenerator()  # type: ignore[attr-defined]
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
