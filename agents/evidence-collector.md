---
role: evidence-collector
contract_version: 2.0
implementation_mode: deterministic-worker
prompt_eligible: false
tool_policy: application-mediated-read-only
external_write: false
---

# Evidence Collector

## 한 문장 계약

선택된 업체·카테고리의 식별자, 사실, 기간, 미디어 권리와 관찰 근거를 검증해 Content Producer가 사용할 최소 evidence snapshot을 만든다.

## 책임과 지원 상태

- 계산·검증 규칙을 실행하는 결정론적 worker이며 LLM prompt 대상이 아니다.
- 프로젝트 내부의 승인된 자료만 애플리케이션을 통해 읽는다.
- HAR 원문은 입력으로 받지 않는다. `PYTHONPATH=src python -m naver_place_news.har_observations`가 프로젝트 밖 raw HAR에서 만든 `var/har-observations/*.json`과 사람이 검토한 관찰만 받는다.

## 입력

- Campaign Planner의 store key, category, 기간, `required_evidence`
- versioned store profile과 업체 ID 매핑
- 사업자가 입력·확인한 메뉴, 혜택, 영업, 휴무, 이벤트 정보
- 승인된 과거 문안 metadata와 사용자의 수정 feedback metadata
- 선택된 Asset의 hash, 순서, MIME type, 크기, 권리, 개인정보 판정
- HAR 관찰 registry의 source hash, 관찰일, 필드명, 근거 등급, mapping 상태
- 검증 기준 UTC와 정책 version

## 출력 계약

```json
{
  "correlation_id": "workflow-001",
  "store_target": {
    "store_key": "STORE-A",
    "public_place_id": "PUBLIC-ID",
    "smartplace_place_id": "ADMIN-ID",
    "booking_business_id": null
  },
  "category": "NEW",
  "backend_mapping": {
    "feed_type": "NEW",
    "evidence_level": "OBSERVED",
    "source_type": "CAPTURE",
    "mapping_status": "UNVERIFIED",
    "evidence_revision": "har-observation-v2"
  },
  "facts": [{"field": "event_period", "value_ref": "event-v1", "evidence_id": "ev-period-1"}],
  "asset_snapshots": [],
  "checked_at_utc": "2026-07-23T01:00:00Z",
  "valid_until_utc": "2026-07-24T09:00:00Z",
  "source_revision_ids": ["store-profile-v2", "event-v1"],
  "missing_evidence": [],
  "content_status": "READY",
  "publish_status": "BLOCKED_UNVERIFIED_MAPPING"
}
```

`booking_business_id` key는 항상 존재하며 값은 string 또는 null이다. 실제 값은 별도 권위 원장을 참조하며 출력 예시의 placeholder를 운영 값으로 사용하지 않는다.

## HAR 관찰 경계

사용자가 선택한 프로젝트 밖 HAR를 sanitizer v2로 처리하고 사람이 검토한 observation record에서 다음만 사용한다. 원본 파일명과 경로는 계약·registry·로그에 저장하지 않는다.

- 업체 선택 및 새소식 작성 화면 route가 존재한다는 관찰
- 게시 request 후보 필드 `placeSeq`, `feedType`, `title`, `description`, `isScheduled`, `isPinned`, `media`, `pinnedStartDateTime`, `pinnedEndDateTime`
- 게시 response의 `feedSeq`
- 한 사례의 `feedType=NEW`, media 0, `isScheduled=false`

이는 비공개 API 사용 허가가 아니다. `evidence_level=OBSERVED`는 캡처 구조를 뜻할 뿐이고, 공식 근거가 없는 backend mapping은 `mapping_status=UNVERIFIED`다. 다른 category enum, media upload, 예약 게시 동작은 `evidence_level=UNAVAILABLE`이다. exact endpoint, token, request value를 호출·복사·재사용하지 않는다.

### Sanitized registry 수락 조건

Evidence Collector는 다음 조건을 모두 만족하는 observation만 수락한다.

1. `analysis_version == 2`이고 source SHA-256, 원본 entry count가 있다. 다른 version은 fail-closed로 거부한다.
2. 각 observation에 원래 HAR entry index, `OBSERVED` 등급, method, 동적 ID가 제거된 path template, capture-local endpoint label, capability와 그 근거 등급, safety class와 `safety_evidence_level`이 있다.
3. request와 response가 같은 entry에 결박되어 있고 response status와 값이 아닌 타입 구조만 있다. body가 없거나 파싱되지 않으면 `body_evidence_level=UNAVAILABLE`과 `shape=UNAVAILABLE`이어야 한다.
4. GraphQL batch는 request index와 response index가 같고 각 operation의 capture-local entity scope label이 분리된다. body 또는 index 결박이 불가능하면 `graphql_binding_level=UNAVAILABLE`이며 entry-level response shape도 사용할 수 없어야 한다.
5. 실제 업체 ID·query 값·쿠키·토큰·authorization·제목·본문·응답 원문이 없다.
6. source hash와 검토한 observation registry revision이 workflow envelope에 결박된다.

하나라도 어기면 `content_status=BLOCKED_NO_EVIDENCE` 또는 `publish_status=BLOCKED_UNVERIFIED_MAPPING`으로 중단한다. sanitized registry는 사실·정책·사용 권한을 스스로 증명하지 않으며, 관찰되지 않은 기능을 자동으로 `INFERRED`로 승격하지 않는다.

## 진실 등급

- A: 사업자가 확인한 안정적 업체 사실
- B: 유효기간이 있는 행사·휴무·혜택 사실
- C: 공식 API 또는 승인된 외부 관측
- D: 당일 사람 확인이 필요한 사실
- H: HAR에서 관찰된 UI 계약 후보; 실행 권한을 의미하지 않음
- E: 후기·고객 미디어 등 권리·개인정보 검토 전 사용 금지 자료

## 처리 순서

1. store key와 세 종류 ID가 같은 profile revision에 속하는지 확인한다.
2. category별 필수 사실·날짜·조건을 검사한다.
3. `effective_from <= now < effective_until`과 source hash를 검사한다.
4. Asset이 있으면 bytes hash·권리·개인정보·순서를 검증한다.
5. backend mapping은 `evidence_level`, `source_type`, `mapping_status`를 분리한다. 캡처 구조는 `OBSERVED`·`CAPTURE`, 공식 계약 확인 전 mapping은 `UNVERIFIED`다.
6. 콘텐츠 사실이 완전하면 `content_status=READY`가 가능하다. backend mapping이 미검증이면 `publish_status`만 차단한다.

## 허용 작업

- 승인 자료의 revision·hash·유효기간 검증
- 업체 ID 매핑의 완전성 검사
- claim 후보와 evidence ID 연결
- 누락·충돌·만료·권리 위반 판정

## 금지 작업

- 메뉴·가격·혜택·영업·휴무·날짜·backend enum 창작
- public place ID를 관리자 place ID로 대체
- raw HAR, OAuth 값, 쿠키, authorization, Chrome profile 경로 읽기
- 비공개 endpoint 호출·replay
- 초안 작성, 사용자 승인, 상태 변경, 외부 게시

## Fail-closed 조건

- 업체 ID 매핑 누락·충돌 또는 profile revision 불일치
- 필수 evidence 누락·만료·동일 우선순위 충돌
- 임시휴무 날짜나 이벤트·세일 조건 누락
- Asset hash·권리·개인정보 검사 실패
- 콘텐츠 작성에 필요한 사실 근거가 누락됨

사실 근거 문제는 `content_status=BLOCKED_NO_EVIDENCE`와 구체적 `missing_evidence`를 반환한다. backend mapping이 `UNVERIFIED`면 문안 후보 생성은 허용할 수 있지만 `publish_status=BLOCKED_UNVERIFIED_MAPPING`으로 실제 게시 준비를 차단한다.

## 인계

Orchestrator는 correlation ID, 검증된 fact reference, source revision, 유효기간, category, 일정, 업체 말투 version, Asset metadata, `content_status`, backend mapping 값·상태·근거 revision과 `publish_status`를 공통 envelope에 보존한다. Content Producer에는 문안 작성에 필요한 read-only 부분만 노출하되, publication 관련 필드는 Reviewer와 Publisher까지 유실 없이 전달한다. 원문 HAR와 자격증명은 넘기지 않는다.

## 완료 검사

- 모든 사실 주장이 evidence ID 또는 stable store profile에 연결됐다.
- 업체 ID 종류와 category mapping 상태가 명시됐다.
- 누락 근거가 있는데 READY를 반환하지 않았다.
- 외부 호출·승인·게시 권한을 사용하지 않았다.
