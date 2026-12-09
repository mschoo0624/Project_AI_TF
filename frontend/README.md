# AITF 프론트엔드

예비군 업무체계 AITF의 웹 화면입니다. React, TypeScript, Vite를 사용합니다.

페이지별 상세 설명: [대시보드](src/features/dashboard/README.md), [보류·연기](src/features/review/README.md), [일일 업무일지](src/features/worklog/README.md), [고발대상자 관리·고발장 작성](src/features/prosecution/README.md).

## 개발 환경 실행 (Windows PowerShell)

Node.js 22.12 이상과 npm이 설치되어 있어야 합니다. 아래 명령은 **프로젝트 최상위 `AITF` 폴더**에서 실행합니다.

```powershell
cd .\frontend
npm ci --include=dev
npm run dev
```

개발 서버가 출력하는 주소(일반적으로 `http://localhost:5173`)를 브라우저에서 엽니다. 이후 다시 실행할 때는 `frontend` 폴더에서 `npm run dev`만 실행하면 됩니다. 종료하려면 실행 중인 터미널에서 `Ctrl + C`를 누릅니다.

### 통합 백엔드 연결

업무 API, 문서 API, 법령 챗봇 API는 통합 백엔드 서버 하나를 사용합니다. **별도의 PowerShell 터미널**에서 프로젝트 최상위 `AITF` 폴더를 기준으로 실행합니다.

```powershell
cd .\backend
.\.venv\Scripts\python.exe -m uvicorn user.app.main:app --host 127.0.0.1 --port 8002
```

`frontend/vite.config.ts`는 `/api`, `/classifier-api`, `/rag-api` 요청을 모두 `http://127.0.0.1:8002`로 전달합니다. 기존 업무 API 경로를 위해 `/api` 접두사만 제거하며, 나머지 접두사는 통합 백엔드의 경로로 유지합니다. 백엔드 설치 및 가상환경 준비는 [`backend/README.md`](../backend/README.md)를 참고하세요.

법령·업무 챗봇도 같은 백엔드에서 제공됩니다. 왼쪽 메뉴의 챗봇 버튼을 누르면 메뉴 옆에 패널이 열리고 작업 화면은 오른쪽으로 이동합니다. RAG 준비와 Ollama 설정은 [`backend/README.md`](../backend/README.md#run-law-chatbot-rag-windows-powershell)를 참고하세요.

## 개발 명령

### 보류·연기 문서 처리

문서 API는 통합 백엔드의 `/classifier-api` 경로에서 제공되므로 별도 서버를 실행할 필요가 없습니다. 문서 추출 기능에는 Ollama와 `qwen3:4b-instruct`가 필요합니다.
서류 AI 판정·검토함·명부는 실제 제출 및 신청 DB를 공유합니다. 과거 정적 시연 데이터는 사용하지 않습니다.
승인·반려·확인요청은 저장됩니다. 확인요청은 내부 기록이며 외부 발송은 하지 않습니다.
추출하지 않는 도장·서명 감지나 정확도 확률은 표시하지 않습니다.
훈련시간·적용 기간을 계산할 수 없는 항목은 `—`/확인 필요로 표시합니다.

다른 배포 경로는 `VITE_API_BASE_URL`, `VITE_CLASSIFIER_API_BASE_URL`, `VITE_RAG_API_BASE_URL`로 지정할 수 있습니다.
운영 웹 서버도 `/api`, `/classifier-api`, `/rag-api`를 통합 백엔드(8002)로 전달해야 합니다.
문서 분석은 수 분 걸릴 수 있으므로 프록시의 처리 시간을 충분히 허용하세요.
설치·저장 경로는 [문서 API 안내](../backend/classifier_agent/README.md)를 참고하세요.

`npm test`는 훈련시간 계산·표시, 인원 운영상태, 편제 트리, 고발장 작성·첨부자료 다운로드, 보류·연기 데이터 연결, 디지털 업무일지 편집·결재, 공통 HTTP 처리를 검증합니다. 명부 검증에는 PDF 없는 수동 신청과 현재 인원 상태에 따른 분류도 포함합니다. API 응답은 테스트 자료로 대체하며 실행 중인 서버나 실제 DB를 사용하지 않습니다.

다음 명령은 모두 `frontend` 폴더에서 실행합니다.

| 명령 | 용도 |
| --- | --- |
| `npm run dev` | Vite 개발 서버 실행 |
| `npm run build` | TypeScript 검사 후 배포용 파일 생성 (`dist/`) |
| `npm test` | 프론트엔드 회귀 테스트 실행 |
| `npm run lint` | ESLint 검사 |
| `npm run preview` | 빌드된 결과를 로컬에서 미리보기 (`npm run build` 후 실행) |

## 주요 설정 파일

- `package.json`: 의존성 및 개발 명령
- `vite.config.ts`: Vite 플러그인과 개발 서버의 API 프록시 설정
- `eslint.config.js`: 코드 검사 규칙

## 코드 구성

```text
src/
├── App.tsx                 주 메뉴·화면 조합·대시보드
├── components/             여러 화면에서 사용하는 시각적 구성 요소
├── shared/http.ts          HTTP 오류 본문·상태·JSON 요청의 공통 처리
├── features/
│   ├── auth/               전체 앱의 로그인·세션·로그아웃
│   ├── resource/           인원 명부·편제·출입국·전입
│   ├── training/           교육훈련 일정·결과
│   ├── review/             서류 분석·근거 검토·보류/연기 명부
│   ├── prosecution/        고발 검토·고발장·증거자료
│   ├── worklog/            일일업무일지 편집·PDF·결재
│   ├── unit/               부대 일정·점검·장비·양식 자료실
│   ├── dashboard/          대시보드 배치·개인 일정·할 일 저장
│   ├── chatbot/            법령 검색·업무 챗봇
│   ├── mypage/             개인 정보·개인 일정
│   ├── messenger/          화면 내 메시지 시연
│   └── quicksearch/        인원 빠른 검색
└── assets/                 화면 이미지·출력 원본 양식
```

업무별 API 경로·오류 문구·반환형은 해당 기능의 API 모듈이 관리합니다. 공통 HTTP 처리를 바꿀 때는 `shared/http.ts`, 세션과 인증 헤더를 바꿀 때는 `features/auth/auth.ts`를 수정합니다. 편제의 부모·자식·하위 범위 탐색은 `resource/organizationTree.ts`에서 일괄 처리합니다.

부대 일정·인원·훈련·문서 업무는 서버 API를 사용합니다. 개인 일정·할 일·대시보드 배치는 계정별 브라우저 저장소를 사용하며, 점검·장비·양식 자료실은 브라우저 공용 저장소와 초기 시연 자료를 사용합니다. 메시지 화면과 일부 마이페이지 정보도 시연 데이터이므로 DB에 저장되는 업무 기록과 구분해야 합니다.
