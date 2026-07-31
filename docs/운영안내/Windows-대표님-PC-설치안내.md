# Windows 대표님 PC 설치 안내

## 현재 배포 범위

이 파일은 `NaverPlaceNews-Windows-Preview.zip` 내부 시험판을 다른 대표님의 Windows 10/11 PC에서 확인하기 위한 절차다.

- 로컬 초안과 사진 미리보기까지만 지원한다.
- 네이버 로그인·업로드·예약·외부 게시 기능은 비활성이다.
- EXE는 아직 코드서명되지 않아 Windows SmartScreen 경고가 나타날 수 있다.
- Codex 또는 Claude 중 사용자가 직접 선택한 provider만 실행하며 자동 전환하지 않는다.

## 1. ZIP 확인

1. ZIP과 함께 전달받은 `NaverPlaceNews-Windows-Preview.zip.sha256`을 같은 폴더에 둔다.
2. Windows 터미널에서 다음 명령으로 hash를 확인한다.

   `certutil -hashfile NaverPlaceNews-Windows-Preview.zip SHA256`

3. 출력값이 동봉된 checksum과 다르면 실행하지 말고 파일을 다시 받는다.
4. ZIP을 새 폴더에 압축 해제한다. ZIP 안의 EXE만 따로 복사하지 않는다.

## 2. 구독 AI 준비

앱은 비밀번호, API 키, token, 계정정보를 입력받거나 저장하지 않는다. 공식 CLI가 보유한 로컬 로그인 세션만 사용한다.

### Codex

- 이 시험판에서 검증한 버전: `codex-cli 0.144.6`
- 공식 안내: <https://learn.chatgpt.com/docs/codex/cli>
- `codex login status`가 정확히 `Logged in using ChatGPT`를 반환해야 한다.
- API-key 인증은 이 제품의 개인 구독 계약으로 인정하지 않는다.

### Claude

- 공식 안내: <https://code.claude.com/docs/en/setup>
- `claude auth status --json`이 로그인 상태와 first-party OAuth/구독 인증을 반환해야 한다.
- API-key, Bedrock, Vertex 등 별도 과금 방식은 개인 구독 계약으로 인정하지 않는다.

Codex 또는 Claude 하나만 준비돼도 사용할 수 있다. 둘 다 설치할 필요는 없다.

## 3. 실행

1. `NaverPlaceNews.exe`를 더블클릭한다.
2. SmartScreen이 표시되면 파일 출처와 SHA-256을 다시 확인한다. 확인되지 않은 파일이면 실행하지 않는다.
3. 브라우저에서 `AI 구독 연결` 카드가 먼저 보이는지 확인한다.
4. 상태 의미:
   - `사용 가능`: 설치·지원 버전·구독 로그인이 확인됨
   - `로그인 필요`: 공식 CLI에서 직접 로그인 필요
   - `설치 필요`: CLI가 없거나 지원하지 않는 버전/실행 방식
5. 설치 또는 로그인 후 `상태 다시 확인`을 누른다.
6. 사용할 provider를 직접 선택하고 매장 조사→12개월 소재 생성을 진행한다.

## 4. 로컬 저장 위치

모든 앱 데이터는 해당 Windows 사용자 계정의 다음 폴더 아래에만 저장한다.

`%LOCALAPPDATA%\NaverPlaceNews`

- DB: `data\local-ui.sqlite3`
- AI 임시 작업: `runtime\ai`
- 운영 코드 로그: `logs\app.log`

`app.log`에는 timestamp와 `CHECK_OK`, `SERVER_READY`, `APP_STOPPED`, `STARTUP_FAILED` 같은 고정 코드만 기록한다. prompt, CLI stdout/stderr, 계정정보, token은 기록하지 않는다.

## 5. 문제 발생 시

1. 앱을 완전히 종료한 뒤 다시 실행한다.
2. Codex/Claude 공식 CLI 상태를 Windows 터미널에서 직접 확인한다.
3. `%LOCALAPPDATA%\NaverPlaceNews\logs\app.log`의 마지막 고정 오류코드만 전달한다.
4. 비밀번호·API 키·token·CLI 인증파일·브라우저 cookie는 전달하지 않는다.
5. 다른 실제 PC 검증이 끝나기 전에는 이 시험판을 정식 설치판이나 자동 게시 제품으로 표현하지 않는다.
