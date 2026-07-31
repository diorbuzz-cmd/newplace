# 네이버 새소식 Windows 1차 시험판

## 이 파일이 하는 일

- `NaverPlaceNews.exe`를 실행하면 이 컴퓨터에서만 접근 가능한 로컬 화면이 열립니다.
- 각 대표님의 컴퓨터에 설치·로그인된 Codex 또는 Claude를 자동으로 찾습니다.
- Codex나 Claude 중 하나만 사용할 수 있어도 AI 소재 생성이 가능합니다.
- 어떤 AI를 쓸지는 작성할 때 대표님이 직접 선택합니다. 실패했다고 다른 AI로 자동 전환하지 않습니다.

## 처음 실행

1. `NaverPlaceNews.exe`를 더블클릭합니다.
2. 브라우저에 **AI 구독 연결** 카드가 표시될 때까지 기다립니다.
3. `사용 가능`이면 바로 사용할 수 있습니다.
4. `로그인 필요`이면 **로그인 창 열기**를 눌러 공식 CLI 화면에서 직접 로그인합니다.
5. `설치 필요`이면 Codex 또는 Claude 공식 CLI를 먼저 설치해야 합니다.

공식 설치 안내:

- Codex CLI: <https://developers.openai.com/codex/cli/>
- Claude Code: <https://code.claude.com/docs/en/setup>

구독 인증 조건:

- 이 시험판의 Codex 지원 버전은 `codex-cli 0.144.6`입니다.
- Codex는 `Logged in using ChatGPT`, Claude는 first-party OAuth/구독 인증만 `사용 가능`으로 인정합니다.
- API-key, Bedrock, Vertex 같은 별도 과금 인증은 개인 구독으로 인정하지 않습니다.

## 개인정보와 저장 위치

- 로그인 정보는 저장하지 않습니다.
- 앱은 공식 CLI가 보고하는 `사용 가능 / 로그인 필요 / 설치 필요` 상태만 표시합니다.
- 매장 초안 DB와 임시 AI 작업파일은 `%LOCALAPPDATA%\NaverPlaceNews` 아래에 저장됩니다.
- 다른 대표님의 컴퓨터나 이 앱 개발자의 노트북으로 인증정보를 보내지 않습니다.

## 현재 안전 범위

- 결과는 `PREVIEW_ONLY` 초안입니다.
- 네이버 로그인, 실제 게시, 자동 발행은 하지 않습니다.
- 이 파일은 코드서명 인증서가 적용되지 않은 **서명되지 않은 1차 시험판**입니다. Windows 경고가 표시될 수 있으므로 먼저 내부 시험용 PC에서만 사용하세요.
- 배포받은 EXE의 SHA-256 값이 함께 제공된 값과 같은지 확인하세요.
