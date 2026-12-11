# 31사단 AI TF · 온빛누리

예비군 인원·편성·훈련과 관련 행정 업무를 한곳에서 처리하는 웹 애플리케이션입니다. Windows 개발 PC에서 실행하는 Electron 시연 빌드도 제공합니다.

## 현재 구현 범위

- **인원·편성:** 인적사항 조회·수정, 전입, 편제 관리, 자동·수동 편성, 출입국 기록 관리
- **훈련:** 훈련 일정·결과·차수·미이수 이월 관리, 무단불참에 따른 고발 대상 판정
- **보류·연기:** 전자 PDF 접수, 유형별 정보 추출과 규칙 검증, 근거 확인·승인·반려, 처리 명부
- **문서:** 고발장 작성·저장·첨부자료, 예비군 편성카드 PDF, 디지털·종이 일일업무일지 저장·결재
- **현황·업무 지원:** 대시보드, 병력·참석 예측, 부대 일정, 법령 검색 챗봇, 업무 Copilot

PDF의 텍스트·표·좌표는 pdfplumber로 읽고 Qwen이 유형별 정보를 추출합니다. 보류·연기 요건은 코드의 규칙으로 검사하며 최종 처리는 담당자가 결정합니다. 법령 챗봇은 준비된 법령 자료를 검색해 답변에 활용합니다. 현재 구현은 제출 문서의 진위를 자동 인증하거나 모든 행정 판단을 AI로 대체하는 시스템이 아닙니다.

## 실행과 문서

설치 의존성·모델·초기 데이터 준비 후 저장소 루트에서 각각 다른 터미널로 실행합니다.

```powershell
# 통합 백엔드
.\backend\.venv\Scripts\python.exe -m uvicorn user.app.main:app --app-dir backend --host 127.0.0.1 --port 8002

# 프론트엔드
npm --prefix frontend run dev
```

문서 AI와 챗봇의 로컬 모델 호출에는 Ollama가 필요합니다. 이미 실행 중인 경우 중복 실행하지 않습니다. API는 하나의 백엔드에 통합되어 있으며 Vite가 업무 API, `/classifier-api`, `/rag-api`를 8002로 전달합니다.

| 문서 | 내용 |
| --- | --- |
| [백엔드](backend/README.md) | 설치·실행, DB, 테스트 자료, 계정과 API |
| [프론트엔드](frontend/README.md) | 웹 실행·공통 설정·페이지별 문서 |
| [문서 분류기](backend/classifier_agent/README.md) | PDF 추출·검증·검토 처리 |
| [법령 검색](backend/RAG/README.md) | 법령 전처리·검색 인덱스·모델 설정 |
| [예측 모델](backend/prediction_agent/README.md) | 대시보드 예측과 캐시 |
| [데스크톱 빌드](desktop/README.md) | 오프라인 빌드 준비·EXE·ZIP 생성 |
| [테스트](backend/tests/README.md) | 전체 검사와 임시 데이터 격리 |

고발장·업무일지 등 개별 화면의 사용법과 저장 방식은 해당 기능 폴더의 README에서 관리합니다. 개발용 권한 우회가 남은 API와 실제 로그인을 요구하는 API가 함께 있으므로 현재 권한 범위는 백엔드 안내를 확인하세요.

## 파일 구조

```text
AITF/
├── frontend/
│   └── src/
│       ├── features/          업무별 화면·상태·API, 공통 인증(auth)
│       ├── components/        공용 UI
│       ├── shared/            기능 간 공통 HTTP 처리
│       └── assets/            화면 자산과 문서 원본 양식
├── backend/
│   ├── user/app/
│   │   ├── api/               업무 HTTP 경로
│   │   ├── models/, schemas/  DB 모델과 입력·응답 구조
│   │   ├── services/          업무 규칙과 공통 조회·처리
│   │   ├── copilot/           업무 챗봇
│   │   ├── formation_card/    편성카드 PDF
│   │   └── worklog/           일지 저장·결재·PDF
│   ├── classifier_agent/     문서 추출·규칙 검증, specifications/, evaluation/
│   ├── RAG/                  법령 전처리·검색·답변
│   ├── prediction_agent/     인원·참석 예측
│   └── tests/                업무·문서 회귀 테스트
├── desktop/                  실행기, 빌드·오프라인 자산 준비 도구
└── presentations/            발표자료
```

`backend/project_ai_tf.db`가 기본 디버그 DB이며, 데모 데이터는 `backend/project_ai_tf_demo.db`로 분리합니다. 빌드에는 선택한 DB 하나만 포함합니다(기본 `debug`, `--db-profile demo`로 변경). DB 실행 경로와 초기화 방법은 [백엔드 안내](backend/README.md#디버그데모-db), EXE 생성은 [빌드 안내](desktop/README.md)를 참고하세요. 제출 원본과 빌드 결과는 소스와 구분해 관리합니다.
