# HAR 근거 분석 지침

## 목적

네이버 스마트플레이스 새소식 화면의 HAR를 자격증명이나 사용자 콘텐츠를 노출하지 않고 구조적으로 분석해, 기능별 `OBSERVED` 근거와 아직 확인되지 않은 범위를 분리한다.

이 절차의 목표는 비공개 API를 호출하거나 재현하는 것이 아니다. 사용자에게 내부 기술 값을 입력하게 하지 않고, 캡처에 실제로 존재하는 요청·응답 구조만 안전한 관찰 registry로 바꾸는 것이 목표다.

## 사용자 계약

- 사용자는 분석할 HAR 파일을 하나 선택한다.
- raw HAR는 프로젝트 밖에 그대로 둔다.
- 시스템은 method, path template, 필드 타입, request-response 결박, capability, safety class를 자동 추출한다.
- 쿠키·토큰·authorization·query 값·제목·본문·응답 원문·실제 업체 ID는 출력하지 않는다.
- 관찰되지 않은 category, media upload, 예약·고정 동작의 근거 등급은 `UNAVAILABLE`로 남긴다. backend mapping의 사용 준비 상태는 별도 `mapping_status=UNVERIFIED`로 둔다.

## 안전 구조

```text
프로젝트 밖 raw HAR
        ↓ 결정론적 sanitizer만 read-only 접근
var/har-observations/*.json
        ↓ 사람 검토와 revision 부여
reviewed observation registry
        ↓
Evidence Collector
```

- raw HAR를 LLM prompt, 대화, Git, Markdown, fixture에 넣지 않는다.
- sanitizer는 네트워크를 호출하지 않으며 private endpoint replay 기능을 제공하지 않는다.
- sanitizer 결과도 private 운영 자료다. `var/har-observations/` 밖으로 복사하거나 공개 문서에 붙이지 않는다.
- 위 “sanitizer만 접근”은 Evidence Collector용 구조 registry pipeline의 경계다. 사용자 확인란의 다섯 Owner Facts 후보만 exact Place ID response mapping에서 메모리 추출하는 별도 localhost 경로는 `HAR_PLACE_IDENTITY_IMPORT_V1` 계약을 따르며 raw를 registry·파일·DB·로그·응답에 쓰지 않는다. 세부 내용은 `docs/운영안내/네이버-har-place-import-계약.md`를 따른다.
- 실제 업체 ID는 값이나 안정적 fingerprint로 기록하지 않고, 한 번의 분석 결과 안에서만 유효한 capture-local opaque label로 분리한다.

## 실행 방법

symlink·junction·reparse alias가 아닌 실제 승인 프로젝트 루트에서 다음 명령을 실행한다. CLI뿐 아니라 `sanitize_har_file` 직접 호출도 동일한 input/output 위치 정책을 sink에서 다시 검증한다.

Git Bash 또는 Hermes의 bash shell에서는 다음처럼 `src`를 import 경로로 명시한다.

```bash
PYTHONPATH=src python -m naver_place_news.har_observations \
  --input "C:\외부경로\capture.har" \
  --output "var/har-observations/capture-review-v2.json"
```

이 프로젝트의 한글 경로에서는 환경에 따라 `uv run`의 Python site 초기화가 CP949 decode 오류를 낼 수 있으므로 검증 없이 기본 명령으로 사용하지 않는다.

입력 조건:

- `.har` 확장자의 기존 regular file이어야 한다.
- 프로젝트 밖에 있어야 한다.
- Windows UNC·network·device namespace 입력은 프로젝트 tree의 alternate alias를 막기 위해 거부한다.
- 경로 component·leaf의 symlink·junction·reparse point, hardlink와 256 MiB 초과 파일은 거부한다.

출력 조건:

- 프로젝트 상대 경로만 허용한다.
- 반드시 `var/har-observations/*.json`이어야 한다.
- 승인 프로젝트와 output parent·leaf의 symlink·junction·reparse alias를 거부한다.
- 다른 내용의 기존 파일을 덮어쓰지 않는다.
- 성공 시 stdout에는 관찰 수, 제외한 민감 entry 수, 출력 상대 경로만 한 줄 JSON으로 표시한다.

## 분석 순서

### 1. 질문과 성공 조건 고정

먼저 확인하려는 기능을 한 문장으로 제한한다.

예: `선택한 업체의 새소식 작성 화면에서 등록 요청과 등록 후 read-back이 각각 관찰되는가?`

한 번에 로그인, 업체 선택, 작성, media, 예약, 게시를 모두 증명하려 하지 않는다.

### 2. Entry 단위 결박

- HAR의 각 request는 같은 entry의 response와만 연결한다.
- URL query는 key 이름만 기록하고 값을 버린다.
- allowlist에 없는 모든 동적·미확인 segment는 `{segment}`로 바꾼다.
- `place`/`store`/`business` 다음 entity 위치는 값이 route allowlist 단어와 같아도 항상 `{segment}`와 capture-local scope label로 바꾼다.
- method, host, path template, status, request/response 타입 구조를 기록한다.
- allowlist MIME·field·query·operation 이름은 고정 canonical spelling만 기록하고, 그 밖의 metadata는 비우거나 capture-local label로 치환한다.
- exact HAR timestamp와 일반 배열의 빈 배열/비어 있지 않은 배열 여부를 포함한 cardinality는 registry에 기록하지 않는다.
- 로그인·OAuth·token·session 관련 path 변형과 반복 percent-encoding, auth query alias, percent-encoded form field, URL-encoded body, GraphQL auth/refresh/SSO operation, secret field가 포함된 entry는 관찰 목록에서 제외한다. raw multipart text가 있거나 `params`가 완전한 list-of-object 형식임을 입증하지 못한 multipart entry도 fail-closed로 제외한다.
- path/query/body entity scope는 raw 값이나 distinct 값 수를 label allocator에 넣지 않고 `(source, canonical field)`당 하나의 capture-local label만 할당한다.
- entry 10,000개, 단일 request URL 65,536자, path segment 256개, query field 1,024개·component 4,096자, form parameter 1,024개를 상한으로 둔다.
- 단일 body text 20,000,000자, metadata 이름 256자, shape depth 6·dict key 64개, traversal depth 12·node 10,000개를 상한으로 둔다.
- private registry는 incremental bounded encoding 중 16 MiB를 상한으로 두며, 초과 입력과 출력은 fail-closed로 거부한다.
- 입력·출력 open 전후 parent identity와 Windows final handle path를 대조한다. native handle-relative output create의 실제 junction 경쟁 조건은 별도 검증 전까지 미검증으로 둔다.

### 3. 기능별 분리

각 entry를 다음 capability 중 하나로 분류한다.

- `ENTITY_SELECTION`: 업체 선택·식별
- `CONTENT_EDITOR`: 작성 화면·초안
- `MEDIA`: 이미지·동영상 업로드
- `SCHEDULING`: 예약·고정
- `CONTENT_SUBMIT`: 등록·수정 후보
- `CONTENT_READ_BACK`: 목록·상세 조회
- `GRAPHQL_OPERATION`: GraphQL operation
- `UNKNOWN`: 근거 부족

한 endpoint가 여러 기능을 대표한다고 추측하지 않는다. `UNKNOWN`을 억지로 분류하지 않는다.

### 4. Safety 분류

- `READ_ONLY`: GET, HEAD, OPTIONS
- `MUTATING`: PUT, PATCH, DELETE, 명시적 GraphQL mutation, 등록·media·예약 POST
- `AMBIGUOUS`: 나머지 POST 등 부작용 여부가 확정되지 않은 요청

`MUTATING` 또는 `AMBIGUOUS` 발견은 호출 허가가 아니다. sanitizer와 Evidence Collector는 해당 endpoint를 호출하지 않는다.

### 5. GraphQL batch 결박

Batched GraphQL은 배열 전체를 하나의 응답으로 뭉개지 않는다.

```text
request operation[0] ↔ response[0]
request operation[1] ↔ response[1]
```

각 operation마다 다음을 별도로 기록한다.

- `operation_name`
- request index와 response index
- variables의 key/type 구조
- capture-local entity scope label
- 해당 response element의 타입 구조

배열 길이가 맞지 않으면 해당 response를 `unavailable`로 둔다. 다른 operation의 결과를 대신 사용하지 않는다.
`graphql_binding_level`은 모든 operation의 request-response index가 결박됐을 때만 `OBSERVED`이며, body가 없거나 배열이 맞지 않으면 `UNAVAILABLE`이다. 이때 entry-level response shape도 `UNAVAILABLE`로 둔다.

### 6. 업체 scope 분리

`placeId`, `placeSeq`, `storeId`, `businessId`, `bookingBusinessId`, `channelId` 등은 서로 다른 의미일 수 있다.

- 값은 저장하지 않고 allowlist field 이름과 capture-local opaque label만 기록한다.
- label이 다른 entry를 같은 업체라고 합치지 않으며, label은 다른 HAR 또는 다른 실행과의 상관관계 키로 사용하지 않는다.
- 공개 Place ID를 관리자 Place ID 또는 예약 Business ID로 대체하지 않는다.
- 실제 ID 매핑은 별도 versioned store profile의 권위 값으로 검증한다.

### 7. 관찰 등급

- `OBSERVED`: 같은 HAR entry에서 직접 확인한 구조
- `INFERRED`: 여러 관찰을 바탕으로 한 해석이며 별도 검토 필요
- `UNAVAILABLE`: 캡처에 없거나 안전하게 결박할 수 없음

sanitizer는 실제 entry의 구조만 `OBSERVED`로 만든다. capability 해석은 `capability_evidence_level=INFERRED`, 분류 근거가 부족한 `UNKNOWN`은 `UNAVAILABLE`로 명시하며, 이를 직접 관찰 사실로 승격하지 않는다. request/response body는 실제 JSON 또는 form 구조를 읽었을 때만 `body_evidence_level=OBSERVED`이며, body가 없거나 안전하게 파싱할 수 없으면 shape와 등급을 `UNAVAILABLE`로 둔다. RFC JSON이 아닌 `NaN`/`Infinity`와 유한 float로 표현할 수 없는 숫자도 `UNAVAILABLE`로 닫는다. `safety_evidence_level`은 결정론적 규칙으로 분류된 경우 `INFERRED`, `AMBIGUOUS`이면 `UNAVAILABLE`이다.

한 사례의 `feedType=NEW`, 빈 media, `isScheduled=false`는 그 사례만 증명한다. 다음을 증명하지 않는다.

- `NOTICE`, `TEMPORARY_CLOSURE`, `EVENT`, `SALE` backend enum
- media upload 흐름
- 예약 게시와 고정 기간
- 수정·삭제 흐름
- 공식 API 또는 사용 권한

### 8. 사람 검토와 Evidence Collector 인계

검토자는 다음을 확인한 뒤 별도 revision을 부여한다.

- source SHA-256과 entry count가 원본 실행 결과와 일치한다.
- 민감 entry 제외 수가 설명 가능하다.
- request-response와 GraphQL index가 올바르게 결박됐다.
- 실제 업체 ID, query 값, 제목, 본문, 응답 값이 남아 있지 않다.
- capability와 safety class가 관찰 범위를 넘지 않는다.
- source hash, registry revision, 검토일을 workflow envelope에 결박한다.

Evidence Collector는 raw HAR가 아니라 검토된 registry만 읽는다. 조건을 만족하지 않으면 `BLOCKED_NO_EVIDENCE` 또는 `BLOCKED_UNVERIFIED_MAPPING`으로 중단한다.

## Registry 핵심 구조

```json
{
  "analysis_version": 2,
  "source": {
    "sha256": "<source-hash>",
    "entry_count": 0
  },
  "excluded_sensitive_entry_count": 0,
  "observations": [
    {
      "entry_index": 0,
      "evidence_level": "OBSERVED",
      "method": "POST",
      "path_template": "/example/{segment}",
      "endpoint_label": "endpoint-0001",
      "capability": "UNKNOWN",
      "capability_evidence_level": "UNAVAILABLE",
      "safety_class": "AMBIGUOUS",
      "safety_evidence_level": "UNAVAILABLE",
      "request": {"body_evidence_level": "UNAVAILABLE", "shape": "UNAVAILABLE"},
      "response": {"body_evidence_level": "UNAVAILABLE", "shape": "UNAVAILABLE"}
    }
  ]
}
```

예시는 일반 HTTP observation의 schema 설명용 placeholder다. `graphql_operations`와 `graphql_binding_level`은 GraphQL path/body로 판정된 observation에만 존재하며, malformed operation이나 non-object response는 `UNAVAILABLE`로 닫힌다. persisted query의 `version`은 JSON 정수 `1`만 허용하고 boolean·float·문자열은 malformed로 처리한다. 운영 값이나 실제 endpoint가 아니다.

## 실패 시 사고 절차

1. 같은 명령을 반복하지 말고 `입력 위치`, `HAR JSON 구조`, `민감 entry 제외`, `request-response 결박`, `GraphQL batch`, `업체 scope` 중 실패 계층을 먼저 찾는다.
2. 같은 접근이 두 번 실패하면 파서 규칙이나 데이터 원천을 바꾼다.
3. 자동완성·조회·등록·read-back처럼 의미가 다른 응답을 하나로 합치지 않는다.
4. 최소 기능 하나의 전체 흐름을 먼저 증명한다.
5. 도구로 확인 가능한 값은 사용자에게 다시 입력시키지 않는다.
6. 실제 실행 결과가 없으면 `미검증`으로 보고한다.

## 개발 검증

Synthetic fixture만 사용하는 회귀 테스트:

```bash
PYTHONPATH=src python -m unittest tests.test_har_observations -v
```

전체 검증:

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
PYTHONPATH=src python -m compileall -q src tests
```

필수 검사:

- auth·token entry 제외
- 쿠키·authorization·query 값 비노출
- 실제 ID·제목·본문·응답 값 비노출
- 동일 entry request-response 결박
- GraphQL operation index 결박
- capture-local 업체 scope label 분리
- submit과 read-back capability 분리
- raw HAR 프로젝트 내부 입력 거부
- private output 경로 외 저장 거부

## 현재 검증 범위

- sanitizer와 테스트는 자격증명이 없는 synthetic HAR로 검증한다.
- 실제 네이버 HAR를 프로젝트에 저장하거나 테스트 fixture로 사용하지 않는다.
- 실제 캡처에 대한 분석은 사용자가 외부 HAR를 지정해 sanitizer를 실행한 뒤 별도 검토해야 한다.
- 실제 캡처를 실행하지 않은 상태에서는 네이버 endpoint·category·media·예약 동작을 완료 또는 지원으로 표시하지 않는다.

## 완료 보고 형식

1. 기존 분석 문제
2. 근본 원인
3. 선택한 기준 원천과 제외한 원천
4. sanitizer 관찰 수와 민감 entry 제외 수
5. 확인된 capability와 safety class
6. 실제 실행·테스트 결과
7. 남은 `INFERRED`·`UNAVAILABLE` 범위
