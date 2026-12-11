# 자동 테스트

프로젝트 루트에서 전체 Python 테스트를 실행합니다.

```powershell
.\backend\.venv\Scripts\python.exe -m pytest -q
```

루트 `pytest.ini`는 업무 API·서비스, 문서 추출·검증, 평가 점수 계산, 법령 전처리·인덱스, 데스크톱 패키징·오프라인 자산 검증 테스트를 수집합니다. DB를 사용하는 테스트는 메모리 또는 임시 SQLite를 사용하며 실제 인원 DB와 제출 기록을 변경하지 않습니다. 모델 호출은 테스트 대역으로 검증하므로 Ollama 실행이나 모델 다운로드가 필요하지 않습니다.

## 배치 기준

업무 테스트는 아래 기능별 폴더에 모읍니다. 한 파일에는 같은 API·서비스·화면 흐름을 다루는 검증을 두고, 서로 다른 기능의 테스트를 큰 파일 하나에 추가하지 않습니다.

| `backend/tests/` 하위 폴더 | 검증 범위 |
| --- | --- |
| `auth/` | 로그인, 계정 관리, 권한 |
| `personnel/` | 인원 등록·조회·수정, 업무 상태 표시 |
| `formation/` | 편제, 배정·추천, 연차 구분, 편성카드 |
| `training/` | 훈련 계획·일정·명부·결과, 이월, 검토 대상, 조회 비용 |
| `transfers/` | 전입 접수·확정 및 훈련 이력 반영 |
| `travel/` | 출입국 기록과 보류·해소 연동 |
| `postponements/` | 보류·연기 승인·취소와 트랜잭션 |
| `classifier/` | PDF 추출, 모델 응답 처리, 규칙 검증, 제출 저장, 평가 채점 |
| `prosecution/` | 고발 대상, 초안·PDF·첨부, 저장·조회, 동대 설정 |
| `worklog/` | 업무 기록, 디지털 일지·PDF, 결재 및 잠금 |
| `copilot/` | 질문 라우팅, 조회·작업 제안, 실행·취소·대화 이력 |
| `dashboard/` | 대시보드 집계와 조회 비용 |
| `unit/` | 부대 일정과 접근 범위 |
| `database/` | 스키마 초기화·이전 및 기존 자료 보존 |
| `data/` | 예시 데이터 생성·초기화·달력 정합성 |
| `support/` | 여러 테스트가 공유하는 DB·HTTP·훈련 데이터 준비 도구 |

법령 검색 테스트는 `backend/RAG/tests/`, 데스크톱의 Python·Node 테스트는 `desktop/tests/`에 둡니다. 프론트엔드 테스트는 `frontend/src/features/<기능>/`의 구현 옆에 `*.test.mjs`로 두며, 공통 HTTP 검사는 `src/shared/`, 테스트 실행 보조 도구는 `frontend/tests/support/`에 둡니다.

파일·테스트는 이름과 기능별로 모아 관리하며 실행 순서에 의존하지 않습니다. Python의 `test_*.py`, 프론트엔드의 `*.test.mjs`는 자동 발견되므로 새 파일을 명령어에 하나씩 등록할 필요가 없습니다. 테스트가 다른 테스트 파일의 fixture를 가져오지 않도록, 공유 준비 코드는 해당 폴더의 `conftest.py` 또는 `support/`에 둡니다.

같은 입력·기대값을 반복한 검증은 통합합니다. API 연결, 규칙 계산, 화면 표시처럼 검증 경계가 다르면 같은 업무라도 별도 테스트를 유지합니다. 현재 코드가 지원하는 구형 데이터 이전·호환성 검증은 오래된 데이터라는 이유만으로 삭제하지 않습니다.

`conftest.py`는 업무·분류기 테스트에서 실제 HTTP 요청을 차단하고, 통합 DB를 기본으로 사용하는 업무일지·서류 제출 저장소를 테스트별 임시 SQLite로 분리합니다. 새 테스트도 외부 서버 대신 모의 응답 또는 프로세스 내부 `TestClient`를 사용해야 합니다.

`backend`에서 특정 업무 테스트만 실행할 수도 있습니다.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/personnel -q
.\.venv\Scripts\python.exe -m pytest tests/personnel/test_person_additional_fields.py -q
```

프론트엔드와 데스크톱 HTTP 게이트웨이는 각각 별도로 확인합니다.

```powershell
npm --prefix frontend test
npm --prefix frontend run lint
npm --prefix frontend run build
npm --prefix desktop test
```

Node 테스트도 실제 외부 API·Ollama를 호출하지 않습니다. 데스크톱 게이트웨이 테스트는 임시 포트의 로컬 HTTP 서버를 만들고 종료합니다. 전체 브라우저 조작이나 실제 모델 품질을 검증하는 E2E 테스트는 아닙니다.

실제 PDF를 언어 모델로 처리하는 평가 스크립트는 위 자동 테스트에 포함하지 않습니다. 실행 방법과 입력·출력은 [분류기 평가 문서](../classifier_agent/evaluation/README.md)를 참고하세요.
