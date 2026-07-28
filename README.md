# Naver Place News Workspace

네이버 스마트플레이스 새소식 문안을 **로컬에서 초안 작성·검토**하기 위한 Python 워크벤치입니다.

> 공개용 저장소에는 비밀값, raw HAR, 브라우저 프로필, 로컬 DB, 운영 인계 문서, 내부 설계 메모를 포함하지 않습니다.

## 현재 범위

- 로컬 웹 UI: Place URL 입력 → 매장 정체성 카드 확인 → 월간 새소식 초안 흐름
- 결정론적 검증: 모델 유효성, 승인 hash, 상태 전이, dry-run read-back
- 테스트 가능한 preview-only 동작
- 기본 공개 버전은 네이버 로그인, 실제 게시, 브라우저 자동 게시를 수행하지 않습니다.

## 설치

Python 3.11 이상이 필요합니다.

```bash
python -m venv .venv
source .venv/Scripts/activate  # Windows Git Bash
python -m pip install -e .
```

`uv`를 쓰는 경우:

```bash
uv sync
```

## 로컬 UI 실행

```bash
PYTHONPATH=src python -m naver_place_news.web_ui --port 8766
```

브라우저에서 열기:

```text
http://127.0.0.1:8766
```

UI 계약 확인:

```bash
PYTHONPATH=src python -m naver_place_news.local_ui_contract_check --url http://127.0.0.1:8766
```

## 테스트

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
PYTHONPATH=src python -m compileall -q src tests
```

## 운영상 주의

- `.har`, `.env`, 쿠키, 토큰, Chrome profile, `var/` 산출물은 Git에 넣지 마세요.
- `var/registered-public-place-api-template.json` 같은 로컬 runtime template은 공개 저장소에 포함하지 않는 것을 기본값으로 합니다.
- `docs/runbooks/har-evidence-analysis.md`와 `agents/evidence-collector.md`는 synthetic fixture 기준의 안전 경계 문서입니다. raw HAR나 실제 credential은 포함하지 않습니다.
- 외부 게시 기능을 추가하려면 정책 검토, 감사 로그, kill switch, 사용자 승인 흐름을 먼저 구현해야 합니다.

## 라이선스

아직 오픈소스 라이선스를 부여하지 않았습니다. 재사용·배포 권한은 저장소 소유자에게 확인하세요.
