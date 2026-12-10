# Windows 데스크톱 빌드

기존 Windows 개발 PC의 Node.js, `backend/.venv`, Ollama 설치를 사용하는 폴더형 EXE입니다. **필요한 파일을 한 번 준비하면 이후 빌드는 인터넷 연결 없이 수행합니다.** 빈 PC에 개발 환경을 설치하는 과정까지 오프라인으로 제공하는 설치 패키지는 아닙니다.

## 최초 준비

저장소 루트의 PowerShell에서 실행합니다. Python 의존성과 Ollama 모델 설치는 [백엔드 안내](../backend/README.md)를 따릅니다.

```powershell
npm --prefix frontend ci --include=dev
npm --prefix desktop ci --include=dev
npm --prefix desktop run prepare-offline
```

`prepare-offline`은 기존 PC 캐시를 우선 재사용하고, 없는 파일만 인터넷에서 받습니다. Electron 공식 SHA256을 검사하고 임베딩 모델로 짧은 문장을 실제 계산한 뒤 파일 해시를 기록합니다. 기본 모델 `BAAI/bge-m3`에는 약 2.3GB의 저장 공간이 필요합니다.

```text
desktop/.offline/
├── electron/electron-v<버전>-win32-x64.zip
├── huggingface/hub/          법령 인덱스 생성용 임베딩 모델
└── model-manifest.json       모델명과 로컬 파일 해시
```

이 폴더는 Git과 배포 ZIP에 포함하지 않습니다. 별도로 백업하거나 다른 개발 PC에 복사할 수 있습니다. 해당 PC의 npm/Python 의존성도 먼저 설치되어 있어야 합니다. Electron 버전 또는 `RAG_EMBEDDING_MODEL`을 변경하면 준비 명령을 다시 실행하세요. 파일 손상은 빌드 전에 감지하며, 손상된 Electron ZIP은 제거 후 준비 명령으로 다시 받습니다.

`RAG_EMBEDDING_MODEL`에 이미 내려받은 모델 폴더를 지정한 경우에는 그 폴더를 직접 사용하고 파일 해시를 검사합니다. 별도로 복사하거나 다운로드하지 않으므로 해당 폴더도 보존해야 합니다. 상대 경로는 `backend/RAG`를 기준으로 해석합니다.

## 오프라인 빌드

```powershell
# 디버그 DB (기본값)
npm --prefix desktop run build
# 디버그 DB를 명시해도 동일
npm --prefix desktop run build -- --db-profile debug
# 데모 DB
npm --prefix desktop run build -- --db-profile demo
```

`debug`는 `backend/project_ai_tf.db`, `demo`는 `backend/project_ai_tf_demo.db`를 선택합니다. 두 옵션을 함께 지정할 수 없으며, 선택한 DB가 없으면 빌드를 중단합니다. 빌드 결과에는 **선택한 DB 하나만** `resources/seed/business.sqlite3`로 포함합니다. 선택하지 않은 DB·백업은 제외하고, 제출 PDF·출입국 첨부도 선택한 DB에서 참조하는 것만 복사합니다. `DB_PATH`, `DATABASE_URL`, `runtime.local.json`은 이 빌드 선택을 바꾸지 않습니다.

선택한 프로필·원본 경로는 `resources/build-manifest.json`의 `databaseProfile`·`databaseSource`에 남습니다. 실행 시 데이터·브라우저 저장소·로그·업무일지 보관 파일은 `%APPDATA%/OnbitnuriDemo/debug`와 `%APPDATA%/OnbitnuriDemo/demo`로 분리합니다. 이전 빌드의 공통 경로에 있던 기록은 삭제하거나 자동 이동하지 않습니다.

시작 시 `init_db()`는 두 프로필 모두 실행용 DB 사본에 적용합니다. 데모는 `DB_REPAIR_LEGACY_DATA=0`으로 필요한 테이블·열·훈련 상태 정책만 보완하고, 고발인 기본정보 삽입·빈 연차/직책 강제 입력·구형 편제 재구성 등의 자료 보정은 생략합니다. `is_test_data` 열이 처음 추가되면 기존 `TEST-` 인원 표시도 이전합니다. 디버그는 `1`로 기존 동작을 유지합니다. 실행기가 이 값을 명시하므로 부모 환경 설정에 따라 뒤바뀌지 않습니다. 예시 데이터 재생성은 실행하지 않으며, 오늘 업무일지 준비와 날짜 기반 훈련·보류 상태 갱신은 기존대로 동작합니다.

빌드에서는 Electron ZIP을 로컬 경로로 직접 지정하고, Hugging Face 및 npm의 온라인 조회를 비활성화합니다. 누락·손상·버전 불일치 시 다운로드를 시도하지 않고 준비 명령과 오류를 표시합니다. 법령 내용이 바뀌면 준비한 모델로 인덱스를 다시 계산하고, 같으면 기존 인덱스를 재사용합니다. 오래된 인덱스를 대신 포함하거나 법령 검색 기능을 생략하지 않습니다.

결과는 `dist-desktop/<빌드시간>/Onbitnuri-win32-x64/Onbitnuri.exe`와 `Onbitnuri-demo.zip`입니다. 초기 데이터·첨부 원본·법령 원본도 로컬에 있어야 합니다. DB를 읽기 전용으로 복사하며, 기존 빌드는 삭제하지 않습니다.

**오프라인 빌드와 앱의 오프라인 실행은 별개입니다.** 실행 환경은 기존처럼 설치된 Python/Ollama와 모델 캐시를 사용하며, 외부 글꼴 등 화면의 인터넷 자원을 모두 내장하는 변경은 포함하지 않습니다. 배포 폴더 사용법은 [RUN.txt](RUN.txt), 초기 데이터·실행 검사·경로 설정은 [백엔드 빌드 안내](../backend/README.md#windows-시연용-데스크톱-빌드)를 참고하세요.

## 빌드 도구 테스트

`tests/`에서 패키징·오프라인 자산·실행기·HTTP 게이트웨이를 검증합니다. 프로젝트 루트에서 실행합니다.

```powershell
npm --prefix desktop test
.\backend\.venv\Scripts\python.exe -m pytest desktop/tests -q
```

## 코드 구성

- `build.py`: 법령 준비 → 프론트엔드 빌드 → 리소스 수집 → 패키징·ZIP 생성 순서를 관리합니다.
- `build_environment.py`: 준비·빌드가 함께 쓰는 경로와 의존성 검사를 정의합니다.
- `build_resources.py`: PDF 양식 매핑, 사용 자산 수집, DB 스냅샷·첨부 복사를 담당합니다.
- `offline_assets.py`, `electron-assets.cjs`: 모델과 Electron을 준비하고 로컬 파일의 무결성을 검사합니다.
- `package.cjs`: 검증한 Electron으로 Windows 폴더를 패키징합니다.
- `main.cjs`, `gateway.cjs`, `loading.html`: 실행 시 창·로컬 서버·프록시·로딩 화면을 담당합니다.
