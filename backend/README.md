# 통합 백엔드

## 인증 상태

일부 일반 업무 API의 `require_roles`는 개발용 권한 우회 상태이며, 토큰 없는 요청을 임시 approver로 처리합니다. 반면 전투편성 변경, 부대 일정, 고발장 작성·저장, 업무일지 작성·결재, 훈련결과 저장·CSV 양식·CSV 가져오기 등은 실제 로그인 계정 또는 부대코드를 별도로 확인합니다. 로그인 화면이 있다는 이유로 모든 API가 보호된 것으로 보면 안 됩니다. 신뢰할 수 없는 네트워크에 노출하지 마세요.

개발 서버의 `DB_STARTUP_MODE` 기본값은 `initialize`입니다. 제시된 Uvicorn 명령으로 실행하면 `init_db()`가 누락된 테이블·열과 필수 훈련 정책을 준비하고, 이어서 식별된 예시 훈련의 날짜·장소를 한 번 보정하고 데모 DB에만 아래 보류·연기 신청 예시를 등록합니다. `DB_REPAIR_LEGACY_DATA=0`이면 고발인 기본정보 삽입, 빈 연차·직책과 감사일시 보완, 구형 편제 재구성을 생략합니다. 기본값 `1`도 의도적으로 비워 둔 테스트 인원의 연차·직책은 채우지 않습니다. 완성된 EXE는 DB 종류와 관계없이 `DB_STARTUP_MODE=validate`를 전달하여 초기화·예시 생성 없이 준비된 구조와 정책만 검사합니다. 잘못된 설정이나 준비되지 않은 DB는 시작 오류로 처리합니다. 다른 DB는 `DB_PATH` 또는 `DATABASE_URL`로 지정합니다. 아래 전체 테스트 초기화는 별도 명령으로 실행할 때만 데이터를 삭제합니다.

## 디버그·데모 DB

두 DB의 업무 데이터와 로그인 세션은 독립적으로 관리합니다. 개발 서버를 시작할 때 기본 디버그 DB에 로그인 계정이 하나도 없으면 데모 DB를 읽기 전용으로 열어 전체 계정의 아이디, 비밀번호 해시, 권한, 활성 상태, 부대코드, 직책, 군번을 복사합니다. 비활성 계정은 그대로 비활성 상태를 유지합니다.

디버그 DB에 계정이 하나라도 있으면 기존 계정과 비밀번호를 유지하며 이후 변경을 동기화하지 않습니다. 데모 DB 파일이 없으면 최초 동대장 계정을 직접 등록할 수 있습니다. 임의로 지정한 다른 DB와 EXE 빌드·실행에서는 계정을 가져오지 않습니다.

| 용도 | 파일 | 사용 방식 |
| --- | --- | --- |
| 디버그 | `project_ai_tf.db` | 로컬 개발용 파일. 개발 서버와 데스크톱 빌드의 기본값 |
| 데모 | `project_ai_tf_demo.db` | 훈련 일정·장소를 정리한 예시 데이터. 개발 실행·빌드 시 `--db-profile demo`로 선택 |

데모 DB로 개발 서버를 실행하려면 `backend`에서 다음 명령을 사용합니다.

```powershell
.\.venv\Scripts\python.exe .\run_server.py --db-profile demo --host 127.0.0.1 --port 8002
```

`--db-profile`을 생략하거나 `debug`를 지정하면 디버그 DB를 사용합니다. 호스트와 포트의 기본값은 각각 `127.0.0.1`, `8002`이므로 아래처럼 줄여 실행할 수도 있습니다.

```powershell
.\.venv\Scripts\python.exe .\run_server.py
.\.venv\Scripts\python.exe .\run_server.py --db-profile demo
```

`run_server.py`는 DB를 선택한 뒤 Uvicorn을 실행합니다. `--reload` 등 추가 Uvicorn 옵션도 전달할 수 있습니다. `--db-profile`은 이 실행기의 옵션이며 기존 `-m uvicorn` 명령에 직접 붙이는 옵션은 아닙니다. 선택한 프로필이 이 프로세스의 기존 `DB_PATH`·`DATABASE_URL`·`CLASSIFIER_DB_PATH`·`WORKLOG_DB_PATH`보다 우선하며, 업무·서류·업무일지가 같은 DB를 사용합니다. 셸의 환경변수와 PDF 원본 폴더는 변경하지 않습니다. 선택한 파일이 없거나 프로필이 잘못되면 서버를 시작하지 않습니다.

이 개발 실행기는 `DB_STARTUP_MODE=initialize`, `DB_REPAIR_LEGACY_DATA=debug:1/demo:0`으로 실행합니다. 기존 `-m uvicorn user.app.main:app` 명령도 계속 사용할 수 있으며, 그 명령은 기존 환경변수 설정을 그대로 따릅니다.

위 개발 서버 명령은 데모 DB 파일에 직접 연결합니다. 구조 보완과 이후 업무 처리가 해당 파일에 저장되므로 원본을 보존하려면 별도 작업 사본을 지정하세요. 데모 EXE는 실행용 사본을 사용하고 원본을 변경하지 않습니다.

디버그 DB로 돌아갈 때는 서버 종료 후 `run_server.py --db-profile debug`로 실행합니다. Git은 데모 DB를 추적하고 로컬 디버그 DB와 백업·배포 결과물은 제외합니다. 데스크톱 빌드의 선택 옵션과 포함 범위는 [빌드 안내](../desktop/README.md#오프라인-빌드)를 참고하세요.

데모 DB를 개발 서버로 직접 실행할 때도 `init_db()`를 호출합니다. EXE에서는 빌드 중 선택한 DB의 임시 사본을 준비하고, 실행 시에는 완성된 사본을 복원하여 검사만 합니다. 업무일지·서류 저장소의 테이블 생성도 실행 중에는 하지 않습니다. 오늘 업무일지 준비, 중단된 분석 상태 정리, 날짜 기반 훈련·보류·편성 상태 갱신은 정상적인 업무 처리로 계속 동작합니다. 고발 예시 6명을 재생성하지 않습니다. 예시 일정 보정은 개발 초기화·빌드 준비의 `seed_initial_examples()`에서 수행하고, `demo.training_calendar.v2` 감사 기록으로 완료 여부를 남깁니다. 이후 재시작은 담당자가 수정한 일정을 유지하며, 명시적인 전체 초기화 후에는 새 예시에도 규칙을 적용합니다.

### 보류·연기 신청 예시

**데모 DB**를 사용하는 개발 서버의 초기화 단계와 데모 EXE 빌드 단계에서만 [예시 PDF](../frontend/public/pdfs/보류연기자예시) 8건을 등록합니다. 각 문서를 인원 및 신청과 연결해 **분석 완료·담당자 승인 대기** 상태로 둡니다. 디버그 DB와 별도로 지정한 DB에는 예시를 추가하지 않으며 기존 제출 기록은 유지합니다.

| 신청자 | 구분 | 신청 유형 | 신청 접수일 |
| --- | --- | --- | --- |
| 홍길동 | 연기 | 질병·심신장애 | 2026-12-10 |
| 홍진호 | 연기 | 각종 시험 응시 | 2026-12-11 |
| 강현우 | 보류 | 경찰관 | 2026-12-14 |
| 최도윤 | 보류 | 소방관 | 2026-12-14 |
| 한승민 | 보류 | 기초생활수급자 | 2026-12-14 |
| 윤지훈 | 보류 | 각급학교 교사 | 2026-12-14 |
| 서태경 | 보류 | 장기질병 | 2026-12-14 |
| 박준서 | 연기 | 경조사·출산·육아휴직 | 2026-12-14 |

신청 예시의 군번은 `YY-DEMO`와 숫자 4자리이며, 앞 두 자리는 아래 가상 복무 이력의 입대연도입니다. 모두 육군 병장 전역으로 설정하며 경찰·소방 등의 문서상 직급과 구분합니다. 전역일은 해당 연도 1월 1일이고 현재 연차는 현재 연도에서 전역연도를 빼서 계산합니다. 원본 PDF의 추출값은 변경하지 않습니다.

| 신청자 | 군번 | 전역연도 | 2026년 기준 연차 |
| --- | --- | --- | --- |
| 홍길동 | `20-DEMO1001` | 2022 | 4 |
| 홍진호 | `21-DEMO1002` | 2023 | 3 |
| 강현우 | `17-DEMO1003` | 2019 | 7 |
| 최도윤 | `18-DEMO1004` | 2020 | 6 |
| 한승민 | `18-DEMO1005` | 2020 | 6 |
| 윤지훈 | `17-DEMO1006` | 2019 | 7 |
| 서태경 | `16-DEMO1007` | 2018 | 8 |
| 박준서 | `18-DEMO1008` | 2020 | 6 |

기존 DB의 해당 예시만 정리하려면 서버를 종료하고 `python align_demo_personnel.py --db <DB경로>`로 메모리 사본의 변경을 확인한 뒤 `--apply`로 적용합니다. `db_backups/`에 온라인 백업을 남기고 군번 FK·JSON 연결 갱신, 폐기된 `가상연기반려1~5`·`가상국외보류1~5`와 종속 자료 삭제, 미결정 제출의 부분 체크 초기화를 한 트랜잭션으로 처리합니다. 공용 훈련 일정과 업무일지·감사 이력, 원본 추출값 및 최종 승인·반려 체크는 유지하며 기존 인적사항이 예시와 충돌하면 중단합니다.

신청 접수일(`received_on`)을 파일 업로드 시각(`created_at`)과 별도로 저장합니다. 홍길동·홍진호는 최초 제출일을 유지합니다. 접수일이 없는 기존 문서는 업로드 시각의 한국 날짜를 사용합니다. 모든 유형에서 접수일을 적용 시작일의 초깃값으로 제안하며 담당자가 수정할 수 있습니다. 종료일을 확인할 수 없거나 접수일보다 이르면 비워 둡니다.

검토 화면의 시연 훈련 기간은 **2027년 1월 11~13일**입니다. 문서상 치료·응시 기간을 훈련일과 대조합니다. 홍길동의 치료 기간은 진단일 기준 8주로 2027년 2월 3일까지이고, 홍진호의 시험일은 2027년 1월 12~13일입니다. 이 비교를 위해 실제 DB 훈련을 새로 만들지는 않습니다.

[등록 코드](user/app/seeds/demo_postponement.py)는 [저장된 추출 결과](demo_data)를 사용하므로 초기화·빌드 때 Ollama를 호출하지 않습니다. 같은 신청 유형·성명·PDF 해시의 기존 제출을 재사용하고, 담당자의 인원 연결·확인·승인·반려 결과를 보존합니다. EXE 실행 중에는 예시를 추가하지 않습니다.

새 예시를 만들 때 원본 PDF와 저장된 추출 결과의 해시가 다르면 중단합니다. 문서를 수정했다면 실제 분석 결과를 다시 준비해야 합니다. 새 분석 자료의 `provenance.replaces_document_sha256`에 명시한 이전 해시와 예시 표식이 일치하는 분석 완료·승인 대기 문서만 같은 제출 ID로 갱신합니다. 원본 PDF·분석 결과를 함께 갱신하고 확인 체크를 초기화하며, 최초 신청일·비고·인원 정보·수동 적용 기간은 보존합니다. 승인·반려된 문서와 일반 업로드는 갱신하지 않습니다. DB 갱신 실패 시 교체한 PDF도 복원합니다. 등록된 원본 PDF는 다른 제출과 같이 `CLASSIFIER_DATA_DIR`에 복사하고, 빌드에서는 배포 사본의 `seed/classifier`에만 저장합니다.

## 코드 구조

| 경로 | 역할 |
| --- | --- |
| `run_server.py` | 개발 서버 실행과 디버그·데모 DB 선택 |
| `user/app/main.py` | 업무·문서·법령 API 통합, 시작·종료 처리 |
| `user/app/api/`, `schemas/`, `models/` | HTTP 경로, 요청·응답 검증, SQLAlchemy 모델 |
| `user/app/services/` | 편성·훈련·출입국·고발장 등의 업무 규칙과 공통 조회 |
| `user/app/formation_card/` | 예비군 편성카드 조회·PDF 출력 |
| `user/app/worklog/` | 업무일지 사건 수집, 디지털 기록, PDF·결재 |
| `user/app/copilot/` | 업무 챗봇의 도구 선택·제안·조회·내보내기 |
| `classifier_agent/`, `prediction_agent/`, `RAG/` | 문서 검증, 예측, 법령 검색 |
| `tests/` | 임시 DB를 사용하는 업무 API·서비스 회귀 테스트 |

현재 업무 규칙과 조회 재사용 구조는 [서비스 문서](user/app/services/README.md), 테스트 실행은 [테스트 안내](tests/README.md)를 참고하세요. 실제 등록 API는 서버의 `/docs`에서 확인합니다.

## 통합 DB 테스트 자료 초기화

`reset_test_data.py`는 **기존 로그인 계정·세션, 예비군, 편성 이력, 훈련/보류/연기/출입국/전입 기록, 감사·대화 이력, 업무일지(PDF 스냅샷 포함), 제출 메타데이터, 저장된 고발 문서, 동대 일정**을 지우고 가상 예비군 106명(일반 시나리오 100명 + 고발 예시 6명)과 테스트 계정 6개를 만듭니다. 부대/분대 구조와 훈련 정책은 보존합니다. 원본 제출 PDF 및 출입국 첨부 파일은 삭제하지 않습니다. 검토함은 초기화 직후 비어 있습니다. 데모 DB는 다음 개발 서버 시작이나 데모 빌드 준비 단계에서 신청 예시 8건을 다시 등록합니다.

백엔드를 먼저 종료하고 `backend` 폴더에서 실행하세요. 확인 옵션 없이는 삭제하지 않습니다.

```powershell
.\.venv\Scripts\python.exe .\reset_test_data.py --db .\project_ai_tf_demo.db --confirm-reset
# 다른 초기화된 DB를 대상으로 시험:
.\.venv\Scripts\python.exe .\reset_test_data.py --db C:\temp\demo.db --confirm-reset
```

대상은 `--db`로 지정하며, 생략하면 공통 DB 설정(`DATABASE_URL`/`DB_PATH`, 기본값은 디버그 DB)을 따릅니다. 실행 전 SQLite 온라인 백업을 `DB 옆\db_backups\<시간>-pre-test-reset\`에 저장하고 무결성을 확인합니다. 삭제·생성·검증은 배타적 트랜잭션 하나로 수행하며 실패하면 롤백합니다. 알 수 없는 테이블이 있거나 분대가 5개 미만이면 중단합니다. **재실행도 현재 데이터를 삭제**합니다. 테스트 날짜는 실행 당일(한국 시간)이며 시간이 지나 만료된 시나리오는 재생성하세요.

### 로그인

모두 로컬 테스트 전용 비밀번호 **`DemoOnly!2026`**을 사용합니다. 운영 환경에서 사용하지 마세요. 기존 계정과 로그인 세션은 유지되지 않으므로 로그아웃 후 다시 로그인하세요.

| 아이디 | 역할 | 부대코드 | 확인할 기능 |
| --- | --- | --- | --- |
| `demo-chief` | 동대장 / approver | `310101` | 주 테스트 계정 |
| `demo-clerk` | 상근예비역 / scheduler | `310101` | 같은 동대 일정 공유 |
| `demo-other` | 동대장 / approver | `310102` | 다른 동대 일정 분리 |
| `demo-audit` | 감사실 / viewer | `3101` | 담당 동대 조회, 일정 쓰기 거부 |
| `demo-outside` | 감사실 / viewer | `9999` | 비담당 동대 조회 거부 |
| `demo-disabled` | 비활성 계정 | `310101` | 로그인 거부 |

동대 일정은 실제 세션·부대 경계를 검사합니다. 다른 API의 기존 개발용 권한 우회는 그대로이므로 이 자료만으로 전체 서비스의 권한 통제가 보장되지는 않습니다.

### 가상 대상자 시나리오

일반 시나리오의 군번은 `TEST-0001`~`TEST-0120` 중 폐기된 `TEST-0031`~`TEST-0040`, `TEST-0076`~`TEST-0080`, `TEST-0106`~`TEST-0110`을 제외한 100개이며, 성명은 `가상<시나리오><1~5>`입니다. 각 묶음은 군종·계급·연차 변형 5명입니다. 고발 예시 6명은 아래의 별도 자료를 사용합니다. 학생 학기 정보 미등록은 의도한 `NEEDS_REVIEW`이며, 데이터 오류로 숨기지 않습니다.

| 군번 끝 번호 | 시나리오 |
| --- | --- |
| 0001–0005 | 0년차, 휴가/비활성 포함 |
| 0006–0010 | 미편성·동원미지정 |
| 0011–0015 | 미편성·향후 훈련 일정 |
| 0016–0020 | 올해 훈련 이수 |
| 0021–0025 | 조기퇴소·일부 시간 인정 |
| 0026–0030 | 불참 미확정: 고발 대상 아님 |
| 0041–0045 | 보류 승인·보류 시간 인정 |
| 0046–0050 | 보류 신청 대기: 승인 후 명부·시간·메인 집계 확인 |
| 0051–0055 | 보류 반려 |
| 0056–0060 | 만료된 보류: 현재 보류 배지 없음 |
| 0061–0065 | 시작 전 보류: 현재 보류 배지 없음 |
| 0066–0070 | 연기 승인 |
| 0071–0075 | 연기 대기 |
| 0081–0085 | 지난 훈련 결과 미등록: 결과 확정/명부 반영 시험 |
| 0086–0090 | 학생훈련 이수·학기 확인 완료 |
| 0091–0095 | 학생 학기 정보 미등록: 검토 필요 |
| 0096–0100 | 국외 체류: 귀국일 입력 후 등록 상태 복구 확인 |
| 0101–0105 | 귀국 완료 |
| 0111–0115 | 올해 이수 완료 + 과거 이월 잔여 |
| 0116–0120 | 7년차 올해 의무 없음 + 과거 이월 잔여 |

추가로 전입 대기 2건, 반려 1건, 확정 1건과 동대별 업무 일정 2개를 생성합니다. 훈련 이력에는 일별 일정을 연결하고 같은 연차·종류·차수·기간·시간·장소의 일정은 공유합니다. 초기 인원은 모두 미편성이며 편성 시험에는 명부의 `편성 대상` 필터를 사용합니다.

예시 훈련장과 날짜는 `demo_training_dates.py` 한 곳에서 정합니다.

| 장소 | 배정하는 예시 훈련 | 날짜 배치 |
| --- | --- | --- |
| 홍길동 예비군훈련장 | 동원훈련Ⅰ형 28시간 숙영 | 월~수 |
| 도깨비 예비군훈련장 | 동원훈련Ⅱ형 28시간 숙영(간부·공군 병 등) | 월~수 |
| 가나다 예비군훈련장 | 동원훈련Ⅱ형 32시간 출퇴근 / 기본·학생훈련 8시간 | 각각 월~목 / 금요일 |
| 소속 동대 및 관할 작계지역 | 작계훈련 | 전·후반기 집중 주간의 월~금에 인원 분배, 각 6시간 |

같은 종류의 훈련은 같은 날·같은 장소에 배정할 수 있으며, 학생예비군의 기본훈련은 기본훈련과 같은 종류로 취급합니다. 작계 정기 1차는 3월·9월 둘째 주를 집중 주간으로 사용하고, 동대별 대상자를 안정된 순서로 월~금에 나눠 배정합니다. 대상자가 충분하면 비어 있는 평일부터 채우며, 인원이 적으면 실제 인원만 배정합니다. 같은 사람의 다른 훈련일은 피하고 2·3차 재부과는 기존의 별도 주간을 유지합니다. 연간 작계 기록은 총 12시간과 전·후반기 각 6시간을 보존합니다. 미이수·연기·보류·예정 기록은 기존 일정 주간보다 앞당기지 않으며, 두 회차는 다른 주에 배치합니다. 미래 훈련을 완료한 것으로 생성하지 않습니다.

근거는 [예비군 교육훈련 훈령](https://www.law.go.kr/LSW/flDownload.do?flSeq=170378759)의 제2조·제13조·제14조와 [병무청 훈련 안내](https://www.mma.go.kr/contents.do?mc=mma0003404)입니다. Ⅱ형은 전부 출퇴근이 아니라 숙영 대상도 있으며, 작계는 동대 건물 안에서만 진행하는 훈련이 아니라 관할 작계지역 훈련입니다. 위 세 장소의 전용화와 요일 배치는 이 프로젝트의 **예시 운영 설정**으로, 실제 훈련의 장소·요일을 일괄 제한하는 법규나 일반 등록 API의 제한으로 적용하지 않습니다.

기존 예시 DB의 일정·장소만 정리하려면 다음 명령을 사용합니다. 첫 명령은 메모리 사본에서 변경 건수를 확인하며, `--apply`는 SQLite 백업 후 한 트랜잭션으로 저장합니다. 식별된 예시 인원의 `가상 테스트 자료` 기록과 고발 예시 원자료에 대응되는 기록만 대상으로 합니다. 예시 인원에게 담당자가 수동 추가한 다른 기록은 변경하지 않습니다. 일별 일정·장소·개인 훈련일·결과 확정일, 값이 있는 통지서 발행/전달일과 `policy.test` 보류·연기 기간을 연결해 조정합니다. 작계는 요일별로 대상자가 나뉘면 공유 일정을 분리합니다. 누락된 통지 정보는 생성하지 않으며 인적사항·편성·이수시간·불참 차수·저장된 문서와 업무 처리 기록은 유지합니다. 다른 종류의 장소·날짜 충돌 또는 개인별 일정 중복이 남으면 롤백합니다. 백엔드를 종료한 뒤 실행하세요.

```powershell
.\.venv\Scripts\python.exe .\align_demo_training_dates.py --db .\project_ai_tf_demo.db
.\.venv\Scripts\python.exe .\align_demo_training_dates.py --db .\project_ai_tf_demo.db --apply
```

### 고발장 작성 예시 6명

디버그·데모 DB 모두 아래 6명을 사용합니다. `frontend` 이력의 `9369c75`에 저장된 인적사항·연차별 이수·불참 기록을 [prosecution_examples.json](demo_data/prosecution_examples.json)에 옮겼습니다. 자료의 기준 연도는 **2026년**이며, 날짜·장소는 위 공통 배치 규칙으로 맞춥니다. 작계의 전·후반기는 메모에 보존하고 훈련 종류는 현재 코드의 `작계훈련`을 사용합니다.

| 군번 | 성명 | 계급·연차 | 고발 근거 |
| --- | --- | --- | --- |
| `14-DEMO0001` | 백진호 | 중사·4년차 | 동원훈련Ⅰ형 1차 무단불참 |
| `23-DEMO0002` | 김동원 | 병장·1년차 | 동원훈련Ⅰ형 1차 무단불참 |
| `23-DEMO0003` | 이동미 | 병장·1년차 | 동원훈련Ⅱ형 1·2·3차 무단불참 |
| `19-DEMO0004` | 박기본 | 병장·5년차 | 기본훈련 1·2·3차 무단불참 |
| `19-DEMO0005` | 최작계 | 병장·5년차 | 전반기 작계훈련 1·2·3차 무단불참 |
| `23-DEMO0006` | 정학생 | 병장·1년차 | 학생예비군 기본훈련 1·2·3차 무단불참 |

훈련 기록은 이수 15건·확정 무단불참 14건입니다. 과거 연차는 이수 상태를 유지하며, 이전 자료에서 비어 있던 인적사항은 임의로 채우지 않습니다. 통지서 전달일은 변경된 훈련일에 맞춰 Ⅰ형은 40일, 나머지는 20일 이전에서 주말이면 직전 평일로 조정하고 한국시간 14:30으로 저장합니다. 인원·훈련 원자료를 넣은 뒤 현재 규칙으로 훈련 집계를 계산합니다.

기존 10명만 교체하는 도구는 `demo_prosecution.py`입니다. 다른 인원·계정·업무 기록은 초기화하지 않습니다. 기존 10명의 연결 자료와 더 이상 사용하는 인원이 없는 일정만 제거하며, 공유 일정과 업무일지·감사 이력은 보존합니다. 군번 충돌이나 예상과 다른 교체 대상이면 중단하고, 이미 6명으로 교체되었다면 재작성하지 않습니다.

백엔드를 종료한 뒤 `backend`에서 실행합니다. `--apply`가 없으면 임시 사본에서만 검증합니다. 적용 시 원본을 `db_backups/<시간>-prosecution-examples/`에 먼저 백업하며, 인원 교체·재계산·검증은 한 트랜잭션으로 처리합니다.

```powershell
.\.venv\Scripts\python.exe .\demo_prosecution.py --db .\project_ai_tf.db
.\.venv\Scripts\python.exe .\demo_prosecution.py --db .\project_ai_tf_demo.db
# 확인한 내용을 각 DB에 적용
.\.venv\Scripts\python.exe .\demo_prosecution.py --db .\project_ai_tf.db --apply
.\.venv\Scripts\python.exe .\demo_prosecution.py --db .\project_ai_tf_demo.db --apply
```

`init_db()`는 이 자료를 생성하지 않습니다. 별도로 전체 초기화 도구를 실행할 때도 `seed_prosecution_examples()`를 공유하므로 폐기된 10명을 다시 만들지 않습니다. 일반 시나리오 날짜는 실행일 기준이지만, 이 6명의 과거 예시는 2026년 자료를 그대로 사용합니다. 이후 연도에 생성하면 전역일·훈련일은 보존하고 현재 연차만 전역일 기준으로 계산합니다. 작계훈련 장소를 정할 동대 최상위 편제가 필요합니다.

### 직책·주특기 참고 자료

직책(편성 시 맡는 역할), 주특기(숫자 코드와 세부 명칭), 병과 분류를 구분합니다. 제공된 육군 이미지의 4자리 코드 77개와 기존 앱의 지원 주특기 코드를 함께 사용합니다. 육군 참고 코드를 다른 군종에 배정하지 않으며, 다른 군종 테스트에는 기존 앱 지원 코드를 사용합니다. 이 목록과 직책 연결은 **테스트/참고 기준**이며 현행 공식 코드, 병과 분류 또는 면허·전문 자격을 인증하지 않습니다. 의무 계열의 특수병과 분류도 테스트용입니다.

일반 시나리오 인원은 네 분류(전투병과·기술병과·행정병과·특수병과)의 직책·주특기를 사용합니다. 예: `1111 소총 → 소총수`, `1112 M60기관총 → 기관총사수`, `1221 K1전차정비 → 전차정비병`. 같은 직책에 대응하는 육군 참고 코드는 적소로, 기존 지원 코드의 적소/유사 우선순위는 그대로 처리합니다. 고발 예시 6명의 인적사항은 과거 자료를 보존하며, 모르는 직책·주특기를 이 참고 자료로 채우지 않습니다.

명부와 전투편성 목록은 직책과 주특기를 별도 열로 보여 주며 주특기 코드로 정렬할 수 있습니다. 명부의 병과별 그룹 및 전투편성의 병과 필터는 네 분류를 사용합니다. 상세 인적사항 수정의 기준표에도 코드·세부명·분류를 표시합니다. 전체 참고 목록은 `/persons/profile-options`의 `specialty_catalog`에 있습니다.

이미 사용 중인 테스트 DB는 전체 초기화 대신 다음 명령으로 **직책/주특기만** 갱신하세요. 백엔드 종료 후 실행하며, 확인된 SQLite 백업과 수정 감사 기록을 남깁니다. 일반 시나리오 100명이 모두 존재해야 하며, 정리 전의 110명·120명 DB도 지원합니다. `DEMO` 군번의 고발 예시 6명은 수정하지 않습니다. 로그인 계정·세션, 훈련, 보류/연기, 출입국, 편성, 원본 파일은 유지하며 전입 자료의 해당 직책/주특기도 맞춥니다.

```powershell
.\.venv\Scripts\python.exe .\reset_test_data.py --update-specialties-only
make dev
```

### 전투편성 테스트 인원 재생성

테스트 인원은 `person.is_test_data` 플래그와 `TEST-`/`가상` 표식으로 구분합니다. `seed_formation_test_data.py`는 이 인원과 이를 참조하는 모든 행(훈련·보류·편성 이력 등)을 지우고, `온빛누리동대` 편제를 `1중대`(직속 1~3분대) + `1~3소대`(각 1~3분대) = 분대 12개 × 11석으로 재구성한 뒤(분대 구분: `5~6년차` 1개, `7~8년차` 1개, 나머지 10개는 시드 42로 `동원지정`/`동원미지정` 5:5), 실명형 3음절 성명과 군번(병사 `xx-xxxxxxxx`, 부사관·장교 `xx-xxxxxx`)으로 288명을 다시 만듭니다. 구분별 자격 인원은 좌석 수+25명(지정 80·미지정 80·5~6년차 36·7~8년차 36)이며 연차 1~4 보병 병장, 대형/중형/소형 운전병(`driver_license_class`), 소총수, 기타 직책, 부사관·장교, 해군/해병대·공군을 포함합니다. 의도적 제외 20명(보류·연기·비활성·0년차·학생예비군·9년차 이상·동원 상태 충돌·동원 구분 미등록), 고발 검토 대상 8명(확정 무단불참: Ⅰ형 4·Ⅱ형 3회차 4, 경고만 표시되고 편성은 가능), 다른 소속 대조군 8명은 최소 인원에 포함되지 않습니다. 생성 후 공용 편성 자격 판정이 설계와 다르면 롤백하고, 분대에 비테스트 인원이 있으면 재구성을 거부합니다. 계정·비테스트 인원은 유지합니다. 운영 DB는 `--allow-live`로 저장소 밖에 보관된 검증된 백업을 지정해야만 허용됩니다(백엔드 중지 후).

```powershell
.\.venv\Scripts\python.exe .\seed_formation_test_data.py --db C:\temp\isolated.db --auto-fill
.\.venv\Scripts\python.exe .\seed_formation_test_data.py --db .\project_ai_tf.db --allow-live C:\backups\....db
```

### 과거 편성 지정 되돌리기 (일회성 마이그레이션)

예전 "편성 시 동원지정 설정" 로직이 바꾼 값은 `revert_formation_designations.py`로 되돌립니다. `formation_designation` 스냅샷이 남아 있고 그 값이 여전히 편성이 기록한 `동원지정`이며 이후 수동 변경 기록이 없을 때만 복원하고, 나머지는 건너뛰고 검토 목록으로 출력합니다(이후 수동 변경·스냅샷 없는 인원·편성이 만든 연차 행에 다른 데이터가 있는 경우 등). 기본은 드라이런이고 `--apply`를 줘야 한 트랜잭션으로 기록합니다. 운영 DB는 seed와 같은 `--allow-live BACKUP` 절차를 요구합니다.

```powershell
.\.venv\Scripts\python.exe .\revert_formation_designations.py --db C:\temp\isolated.db           # 드라이런
.\.venv\Scripts\python.exe .\revert_formation_designations.py --db C:\temp\isolated.db --apply
```

### 전투편성 자격 및 기존 편성 정리

- **분대 구분**: 각 분대에는 `5~6년차`, `7~8년차`, `동원지정`, `동원미지정` 중 하나의 구분이 있습니다(`squad.category`). 개인 구분은 저장하지 않고 연차와 동원 분류에서 매번 계산합니다(`formation_rules.squad_category_for`). 병 1~4년차·간부 1~6년차는 동원 분류(지정 → `동원지정`, 미지정 → `동원미지정`), 병 5~6년차는 `5~6년차`, 7~8년차는 `7~8년차`, 9년차 이상은 `9년차 이상`으로 제외합니다. 동원 연차에 저장 값과 현재 연차 값이 모두 비어 있으면 `동원 구분 미등록`으로 제외합니다.
- 한 분대 안에서는 **분대 구분·인원 구분(병사/부사관/장교)·군별 그룹**이 같아야 합니다. 해군과 해병대는 같은 군별 그룹이고 그 외 군별은 분리합니다. **직책은 섞일 수 있습니다.** 구분이 없는 분대에는 편성하지 않습니다(`분대 구분 미지정`).
- 편성 자격은 **활성 등록(`active`)·1~8년차·직책 등록·학생예비군 아님·현재 유효한 보류/연기/일부보류 없음·저장 동원 상태와 연차별 동원 상태에 실제 충돌 없음**입니다. 두 동원 상태가 모두 있고 서로 다르면 `동원 상태 확인 필요`로 제외합니다. 한쪽이 없으면 충돌로 보지 않고, 동등한 별칭은 같은 상태로 취급합니다. 대기/반려/만료/시작 전 신청은 그 자체로 제외 사유가 아닙니다.
- 전투편성 후보는 선택한 편제 단위의 최상위 동대 이름과 `Person.unit`이 일치하는 미편성 인원입니다. 비교 전에 양끝 공백을 제거하고 Unicode NFC 정규화를 적용하지만, 내부 공백 제거·부분 문자열·유사 이름 매칭은 하지 않습니다. 다른 동대, 빈 소속, 불일치 소속은 배정하지 않고 `소속 불일치`로 집계합니다.
- 배치 검증은 `formation_rules.PlacementContext.placement_error` 하나로 자동편성 미리보기·확정, 끌어서 바꾸기, 수동 편성, 추천, 전입, 되돌리기에 공통 적용합니다. 실패 사유 순서는 `분대 없음` → `소속 불일치` → 개인 제외 사유 → `분대 구분 미지정` → `분대 구분 불일치` → `군별 불일치`/`인원 구분 불일치` → `정원 초과`입니다.
- **분대 내 순위 (1·2·3순위·기타)**: 기본값은 1순위 보병(병 탭은 병장만, 연차 4→1), 2순위 운전병(면허 대형→중형→소형, `person.driver_license_class`), 3순위 나머지 전체이며 기타는 비어 있습니다. 동대마다 병/부사관/장교 탭별로 직책·주특기(목록은 `services/specialties.py`의 기존 카탈로그에서 읽음)를 1·2·3순위·기타에 배치하고 구간 안 순서와 세부 순서(적합 순, 연차 높은/낮은 순, 면허 큰/작은 순)를 고를 수 있습니다. 한 항목은 한 구간에만 들어가고, 탭을 바꾸면 목록에 없는 항목은 기타로 갑니다(기본 탭은 3순위). 주특기 항목이 직책 항목보다 우선하며 충돌 시 편집기에 경고를 표시합니다. 소총수는 어느 분대에나 들어갈 수 있고 같은 구간 안에서 마지막입니다. 순위는 자격·분대 호환을 바꾸지 않습니다. 규칙은 `organization_node.ranking_rules`(JSON, 버전 포함)에 저장하며 `services/ranking_rules.py`의 공통 정렬 키를 미리보기·분대별 배치 가능 인원·교체 강조·`GET /squads/{id}/candidates`·전입 1~3순위·훈련 일정 대상자 목록이 모두 같은 규칙으로 사용합니다.
- **순위 기준 API**: `GET /organization/{id}/ranking-rules`(규칙·카탈로그·경고), `POST .../ranking-rules/try`(저장 없이 "N명의 순위가 바뀜" 비교), `PUT .../ranking-rules`·`POST .../ranking-rules/reset`(`require_authenticated_scheduler`, `expected_version`이 다르면 409). 저장·초기화는 이전/새 규칙과 사용자·시각을 `AuditLog`(`organization.ranking_rules`, `organization.ranking_rules_reset`)와 업무일지 이벤트로 남깁니다. 미리보기는 `ranking_rules.version`을 반환하고 확정 요청의 `ranking_rules_version`이 현재 버전과 다르면 409로 새 미리보기를 요구합니다. 예전 부사관·장교 순서(`cadre_priority`)는 규칙을 저장하기 전까지 읽기 전용 "이전 순서"로 계속 적용되며, `PUT /organization/{id}/cadre-priority`와 미리보기의 `cadre_priority` 입력은 제거되었습니다. 한계: 동대별 권한 범위는 아직 없어 인증된 편성 담당자는 어느 동대의 규칙이든 변경할 수 있습니다. 같은 인원 구분 안의 순서는 이전 순서와 같지만, 병사·간부를 한 목록에서 정렬하는 훈련 대상자 목록은 이전 부사관·장교 순서를 쓸 때 병사와 간부가 섞이는 순서가 일부 달라질 수 있습니다.
- **마이그레이션 백업**: 시작 시 `ranking_rules` 열이 없는 파일 DB에 열을 추가하기 직전 한 번만 `<DB파일>.bak-YYYYMMDD-HHMMSS` 온라인 백업을 만들며, 백업에 실패하면 시작을 중단합니다. 열이 이미 있으면 백업하지 않습니다.
- **채우는 순서**: 범주는 5~6년차 → 7~8년차 → 동원지정 → 동원미지정 순서로 처리합니다. 대상 분대는 일부 채워진 분대(남은 자리가 적은 순)를 먼저, 그다음 빈 분대를 중대 → 소대 → 분대의 숫자 순서로 채웁니다. 노드 ID는 순서에 쓰지 않습니다. 자동편성, 전입 1~3순위, 추천이 같은 순서 함수(`ordered_targets`)를 사용합니다.
- **전입 등록**: 확인 후 인원 등록 시 현재 동대(최상위 편제 중 가장 먼저 만들어진 동대, 기본 `온빛누리동대`)를 전입 동대로 사용합니다. `GET /transfers/{id}/assignment-recommendations`는 `receiving_root_id`를 생략하면 현재 동대를 선택해 `receiving_root_id`/`receiving_unit`으로 돌려주고, 화면은 확정 요청에 같은 `receiving_root_id`를 보냅니다. 등록된 `Person.unit`만 전입 동대로 설정하고 접수 기록의 이전 소속은 보존합니다. 확인 창은 해당 동대의 전체 분대, 배정 가능한 1~3순위, 현재 편성률과 1명 배정 후 예상 편성률(인원/정원)을 표시합니다. 일부보류·학생 등 자격 제외 및 정원/구분/군별 불일치는 배정 불가로 표시하고, 자격 제외자는 미편성으로 등록합니다. 추천·경고 조회 실패 시 오류를 표시하고 확정 창을 열지 않습니다. 확정 요청에서 `receiving_root_id`를 생략하면(예: Copilot 승인) 기존 접수 소속 기준 동작을 유지합니다.
- **전입 훈련 이력**: 확정 트랜잭션에서 제출된 훈련 기록을 저장한 뒤 해당 인원의 현재 연차 결과만 재계산합니다. 지난 연차 기록은 이력으로 저장하며, 확정 중 이월·이월 배분·지난 연차 결과·연도별 동원 상태를 생성하거나 변경하지 않습니다. 이월 내역이 포함된 신청은 확정할 수 없으며 검토 대기로 남습니다. 인원 상세의 `올해 전입 인정`은 올해 전입 이력 중 시간 인정 상태의 합계이며 완료 판정이나 이월 조정이 아닙니다.
- **자동편성은 미리보기 → 수정 → 확정**입니다. `POST /organization/{id}/auto-fill/preview`는 아무것도 쓰지 않고 `snapshot_id`, 분대별 제안 인원, 1·2·3순위별 남은 인원, 빈자리(자리 수), 예상 편성, 제외 사유별 인원 수를 반환합니다. `.../validate`는 끌어서 바꾼 계획을 검증해 사유를 돌려주고, `.../confirm`은 같은 쓰기 잠금 안에서 한 트랜잭션으로 모든 배치를 다시 검증해 적용합니다. 미리보기 이후 자료가 바뀌면 409로 새 미리보기를 요구하며, 하나라도 실패하면 전부 롤백합니다. 인원마다 감사 기록(고발 검토 경고 포함)을 남깁니다. 예전 `/organization/{id}/auto-fill`, `/squads/assignments/auto`, `/squads/{id}/fill-positions`는 410을 반환합니다.
- **편성은 동원 분류와 훈련을 바꾸지 않습니다.** 편성·확정·해제·이동은 인적사항과 연차별 동원 분류, 훈련 결과, 이월, 연차 이력을 읽기만 합니다. 동원 분류는 인적사항 수정(`PATCH /persons/{id}`, 담당자 이상, 감사 기록)으로만 바꿉니다.
- 학생예비군 또는 일부보류 분류는 인적사항이나 현재 연차 기록 중 어느 쪽에 있어도 실제 제외 사유로 적용합니다. 학생/일부보류 전환, 직책·등록 상태 변경 또는 보류/연기 승인으로 자격을 잃은 사람은 자동 해제합니다. 연차 +1은 자동이지만, 연차로 구분이 바뀐 사람은 분대에 남긴 채 `편성 확인 필요`로 표시하고, 해제·구분 변경은 전투편성 화면의 **연차 변경 검토**에서 사람별 이전/새 구분·분대 계열·훈련을 확인하고 승인해야 적용됩니다. 미리보기 이후 자료가 바뀌면 다시 검토해야 합니다. 자동 해제는 이전 배정 행을 `released`로 남기고 감사 기록을 추가하며 자동 재편성하지 않습니다.
- 적용 전에 백업한 격리 SQLite 복사본에서만 다음 읽기 전용 명령으로 기존 9년차 이상 배정자, 혼합 연차 분대 및 간부 훈련 계획을 확인합니다. 이 스크립트는 DB를 변경하지 않으며 적용은 화면에서 검토·승인합니다.

```powershell
.\.venv\Scripts\python.exe .\migrate_formation_year_bands.py --db <격리-복사본-경로> --dry-run
```
- 기본 분대 정원은 `models/squad.py`의 `DEFAULT_SQUAD_CAPACITY = 11` 한 곳에서 정의합니다. 설정된 양수 정원을 자동편성 미리보기·확정과 수동 확정에 적용하며 서버 재시작으로 11명으로 덮어쓰지 않습니다. 별도의 임시 DB에서 정원 2·11·14명, 초과 인원 및 세 가지 호환 조건(분대 구분·인원 구분·군별 그룹)을 검증하므로 기존 시연 데이터는 바꾸지 않습니다.
- 아래 정리 명령은 현재 자격이나 분대 구분에 맞지 않는 분대원을 해제합니다. 초기화가 아니며, 로그인·훈련·보류/연기·출입국·전입 자료와 동원 분류는 유지합니다. 백엔드 종료 후 실행하며 SQLite 백업을 먼저 남깁니다.

```powershell
.\.venv\Scripts\python.exe .\reset_test_data.py --reconcile-assignments
make dev
```

### 화면 간 상태 기준 및 검증

- 명부 상태는 단일 등록 상태가 아니라 연결 자료에서 계산한 복수 배지입니다. 보류/연기는 승인 상태·한국 기준 현재 날짜·달력 연도를 확인합니다. 기간이 없는 승인은 해제 전까지 적용됩니다. 일부보류 동원 상태 및 출입국 확정 보류도 표시합니다.
- 화면의 `상태`는 명부·프로필·전투편성·전입·보류/연기 화면에서 같은 계산 결과를 사용합니다. `학생예비군`, 0년차·비활성·미등록 사유를 숨기지 않습니다. `동원미지정`은 작은 **정보 태그**이며 자격이 있으면 `편성 대상` 또는 `편성 완료`와 함께 표시됩니다. 등록 전 전입은 `전입 확인 대기`/`전입 반려`로 구분합니다.
- 수정/등록 양식의 `등록 상태`는 내부 활성/휴가/비활성 값입니다. `active` 자체를 `복무 중` 또는 `편성 대상`으로 표시하지 않습니다. 표시 배지를 바꾸기 위해 기존 동원 상태나 훈련·승인 자료를 변경하지 않습니다.
- `resolve_person_status()`의 동일한 실제 제외 사유를 배지와 `assignment_blockers()`가 사용합니다. 인적사항과 현재 연차의 동원 값이 **둘 다 있고 의미가 다를 때만** `동원 상태 확인 필요`를 표시하고 편성을 차단합니다. 단, 한쪽 값이 없거나 동등한 별칭이면 충돌이 아닙니다. 학생/일부보류도 실제 제외 사유로 계속 적용합니다. 편성은 동원 분류를 바꾸지 않습니다.
- 자격을 만족하고 분대의 세 가지 조건도 일치하는 기존 분대원은 `편성 완료`, 자격을 잃었거나 분대 구분이 맞지 않는 인원은 `편성 확인 필요`로 표시합니다. 연차 관련 경고는 검토·승인 전까지 남습니다.
- 화면·필터 표시·CSV의 `편성 대상`은 동원 분류와 무관하게 공통 개인 자격을 만족하는 미편성 인원입니다. **호환되는 빈자리를 보장하지 않으며 훈련 소집 가능이라는 뜻도 아닙니다.** 개인별 호환 빈자리 지표는 아직 제공하지 않습니다.
- 자동편성 결과는 실행 전 `예상 편성 M명`과 `빈자리 N개`(사람이 아닌 자리 수), 실행 후 `신규 편성 M명`, 제외 사유별 인원 수(`소속 불일치` 포함)를 표시합니다. 남은 대상이 있어도 분대 구분·인원 구분·군별 그룹에 맞는 분대가 없으면 빈자리를 채우지 않습니다. 분대를 선택하면 `GET /squads/{id}/candidates`가 공통 순위로 1·2·3순위 후보와 사유를 보여 주며, 빈 분대는 순위별 상위 3명을 보여 줍니다. 미리보기 확정 API는 편성 후보가 없을 때 오류로 종료됩니다. 편제 노드가 선택되지 않은 경우 자동편성은 비활성화됩니다.
- **훈련 일정 대상자**: `GET /reservists/training-schedules/{id}/eligible-people`(읽기 전용)는 일정과 같은 연차이면서 훈련 계획에 그 훈련 유형이 있는 사람 중 보류·연기·비활성·직책 미등록·동원 상태 충돌이 없고, 잔여 시간이 있으며, 같은 날짜의 다른 예정 일정에 이미 부과되지 않은 사람을 1·2·3순위로 묶어 반환합니다. 제외된 사람과 사유(`훈련 유형 불일치`, `일정 중복` 등)도 함께 반환합니다. 일정에는 날짜만 있어 시간대 중복은 같은 날짜로 판정합니다. 통지 기한(35일 등)은 아직 코드에 없으며(출입국 규칙의 30일만 있음) 별도 단계에서 설정값으로 추가합니다.
- 명부(`/persons/roster`)와 분대 목록(`/squads`)은 선택 표시 열을 위해 `formation_category`(개인 구분), `squad_category`(소속 분대 구분), `training_type`을 함께 반환하고, 분대 목록은 이수/필요/잔여 시간과 구분 불일치 표시(`category_mismatch`)도 반환합니다.
- `고발 검토 대상`은 전체 훈련 이력의 확정 불참 규칙에 따른 **검토용 경고이며 확정 고발이 아닙니다.** 미확정 불참이나 단순 잔여 시간만으로 붙이지 않습니다. 의도적으로 공통 자격 함수와 자동편성 우선순위에서 제외하므로 다른 자격을 충족하면 편성됩니다. 분대 명부에도 경고를 표시하고, 개인 편성·Copilot 편성/이동·전입 확정·되돌리기의 분대 복귀 전에 최신 경고를 조회하여 해당 인원이 있으면 확인을 받습니다. 단순 편성 해제에는 이 확인을 요구하지 않습니다. 조회 실패는 편성을 진행하지 않고 오류를 표시합니다. 편성 감사 행에는 `review_only`, `review_warning`, 인원별 `review_flagged_assignments`를 기록합니다.
- 호환성을 위해 API·내부 키는 `편성 가능`, `고발대상자` 그대로 유지하고 사람에게 보이는 문구만 위와 같이 매핑합니다. 검토 화면의 `해당없음`은 현재 보류/연기 분류가 없다는 뜻이지 편성 자격을 의미하지 않습니다.
- 일부보류는 저장 분류이고 화면에서는 `보류` 배지를 표시하며 편성을 차단합니다. 메인 집계는 **지표별 사람 수**입니다. 같은 사람의 보류와 연기는 합산 지표에서 한 번만 세지만 다른 지표에는 중복 포함될 수 있으므로 지표 합계를 전체 인원으로 해석하지 않습니다.
- 명부의 막대·잔여 시간·미이수 필터/정렬 및 메인 훈련 이수 인원은 **올해 의무 시간** 기준입니다. 누적 막대/숫자는 명부에서 제거했지만 상세 프로필과 훈련 검토 목록의 과거 이월 계산은 유지합니다.
- 보류/연기 명부에는 PDF 없는 수동 신청도 표시하며 현재 분류는 공통 명부의 배지를 따릅니다. 서류 승인 변경 시 자원관리 명부도 다시 조회합니다.

편성 제외 사유는 함께 존재할 수 있으며 모두 배지로 표시합니다:

| 조건 | 표시 배지 |
| --- | --- |
| 현재 적용되는 보류(일부보류 포함) / 연기 | 보류 / 연기 |
| 비활성 / 휴가 / 국외 등록 상태 | 비활성 / 휴가 중 / 국외 체류 |
| 알 수 없는 등록 상태 | 등록 상태 확인 필요 |
| 0년차 / 연차 없음 / 음수 연차 | 0년차 / 연차 미등록 / 연차 확인 필요 |
| 직책 없음 또는 공백 | 직책 미등록 |
| 인적사항 또는 현재 연차가 학생 | 학생예비군 |

동원미지정 정보 태그 자체는 편성을 제한하지 않습니다. 인원 정보와 연차별 동원 상태가 충돌하면 확인 전까지 편성에서 제외합니다.

자동 검증은 임시 DB에서 백업 복원 가능성, 재실행/실패 롤백, FK 무결성, 메인·명부·고발 집계 일치, 실제 로그인/동대 접근, 보류 승인·훈련 결과 확정·귀국·전입 확정의 페이지 반영을 확인합니다. 외부 Ollama/RAG 응답 품질, 실제 문서 진위, 모든 화면 조작을 인증하는 자료는 아닙니다.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/data tests/dashboard tests/training/test_review_queries.py tests/prosecution/test_prosecution_target_queries.py tests/travel tests/unit -q -p no:cacheprovider
# frontend 폴더:
npm test
npm run build
```

## Windows 시연용 데스크톱 빌드

소스와 빌드 도구는 Git으로 관리하고, `dist-desktop/`의 실행 파일·ZIP·DB는 Git에서 제외합니다. 다른 Windows 개발 PC에서도 아래 순서로 빌드할 수 있습니다. Node.js 22.12 이상/npm, Python 가상환경 및 이 문서의 Ollama 설치를 먼저 준비하세요.

저장소 루트에서:

```powershell
# 최초 설치 또는 package-lock.json 변경 후
npm --prefix frontend ci --include=dev
npm --prefix desktop ci --include=dev

# 인터넷 연결 중 최초 1회: Electron ZIP과 법령 임베딩 모델 준비
npm --prefix desktop run prepare-offline

# EXE와 ZIP 생성 (이후에는 인터넷 없이 실행 가능)
npm --prefix desktop run build
# 데모 DB를 사용하는 EXE와 ZIP 생성
npm --prefix desktop run build -- --db-profile demo
```

빌드 시작 시 Node 의존성을 검사합니다. `@electron/packager`를 찾지 못한다면 위의 **desktop 설치 명령**을 실행하세요. 프론트엔드 의존성 설치만으로는 EXE 패키징 도구가 설치되지 않습니다.

오프라인 빌드 파일은 Git에서 제외되는 `desktop/.offline/`에 저장합니다. 빌드는 파일 무결성을 확인하고 로컬 파일만 사용하며, 누락 시 자동 다운로드 대신 준비 명령을 안내합니다. Electron 버전이나 임베딩 모델 변경 시 준비 명령을 다시 실행하세요. 자세한 파일 구조와 준비 범위는 [데스크톱 빌드 안내](../desktop/README.md)를 참고하세요.

결과는 `dist-desktop/<빌드시간>/Onbitnuri-win32-x64/Onbitnuri.exe`와 같은 위치의 `Onbitnuri-demo.zip`입니다. 폴더 전체가 실행 단위이며, ZIP은 별도 보관·공유용입니다. Python은 `backend/.venv/Scripts/python.exe`, Ollama는 설치 경로를 빌드 시 기록합니다. 다른 PC에서 빌드하려면 그 PC에도 의존성 설치가 필요합니다. 완성된 빌드 폴더를 다른 PC로 옮기는 경우 `resources/runtime.json`에서 설치 경로를 맞추세요.

빌드에는 선택한 DB 하나만 `resources/seed/business.sqlite3`로 포함합니다. 기본값 `debug`는 `backend/project_ai_tf.db`, `--db-profile demo`는 `backend/project_ai_tf_demo.db`를 사용하며, 선택한 파일이 없으면 빌드를 중단합니다. 선택하지 않은 DB와 백업 파일은 포함하지 않습니다. 선택 결과는 `resources/build-manifest.json`의 `databaseProfile`, `databaseSource`에서 확인할 수 있습니다.

해당 DB가 참조하는 제출 원본 PDF는 `backend/classifier_agent/data/`, 출입국 첨부는 `backend/travel_files/`에 준비하세요(`TRAVEL_FILES_DIR` 설정 시 해당 경로 사용). Git에서 제외된 첨부는 다른 작업자에게 별도로 전달해야 합니다. 빌드는 원본 DB를 읽기 전용으로 복사한 뒤, 임시 사본에 DB 구조와 정책을 준비합니다. 신청 예시는 데모 사본에만 등록합니다. 예시 PDF는 저장소 원본과 분석 해시를 확인하여 복원하고, 나머지 DB 참조 첨부를 수집합니다. `user.app.database_setup`이 처리하며 원본 DB는 수정하지 않습니다. 준비 후 추가된 PDF까지 참조 파일을 검사하고 누락 시 빌드를 중단합니다. 실행할 때마다 `%APPDATA%/OnbitnuriDemo/<debug 또는 demo>/data`를 완성된 사본으로 복원하지만, `init_db()`·예시 생성·구조 보정은 다시 실행하지 않습니다. 시연에서 변경한 기록은 다음 실행 시 사라집니다. 브라우저 저장소도 실행마다 새로 시작합니다. 업무일지 별도 보관 DB는 빌드에서 빈 구조를 준비하고 최초 실행에만 배치하며, 기존 보관 DB는 덮어쓰지 않습니다. 두 프로필의 실행 데이터·로그·업무일지 보관 경로는 분리되며, 이전 `%APPDATA%/OnbitnuriDemo/archives` 기록은 삭제하거나 자동 이동하지 않습니다.

`npm run build`는 먼저 법령 원본을 전처리하고 준비된 로컬 임베딩 모델로 검색 인덱스를 생성해 아래 위치에 자동 포함합니다. 모델 다운로드는 `prepare-offline` 단계에서만 수행합니다. 조문 내용·모델이 같고 기존 인덱스가 정상이면 벡터를 재사용합니다. 생성 실패 시 배포 빌드를 중단합니다. 빌드 후 세 파일을 수동으로 교체하는 방식도 계속 지원하며, 앱을 재실행하면 반영됩니다.

```text
resources/backend/RAG/data/processed/laws.jsonl
resources/backend/RAG/data/index/embeddings.npy
resources/backend/RAG/data/index/index_info.json
```

세 파일은 같은 원본과 임베딩 모델(기본 `BAAI/bge-m3`)로 생성한 세트여야 합니다. 빠진 경우 다른 기능은 실행되지만 법령 검색은 사용할 수 없습니다. 챗봇 기본 모델은 `qwen2.5:7b`, 문서 분석은 `qwen3:4b-instruct`이며 `resources/runtime.json`에서 지정합니다.

앱은 사용 가능한 로컬 포트에 전용 백엔드와 Ollama를 실행하고, 닫을 때 해당 프로세스 트리만 종료합니다. 기존 개발 서버나 기존 Ollama를 종료하지 않습니다. 사용 중인 개발 PC의 모델 저장소를 공유하며 모델 파일 자체는 배포본에 복사하지 않습니다.

생성된 EXE에 `--smoke-test`를 전달하면 창을 표시하지 않고 로그인 화면·DB 연결·문서 API·법령 검색의 실행 검사를 한 뒤 종료합니다. 이 검사는 `%TEMP%/OnbitnuriDemo-smoke-*`의 임시 데이터만 사용하며 기존 시연 데이터와 업무일지를 초기화하지 않습니다. 출력되는 `SMOKE_RUNTIME` 경로에 `desktop.log`, 성공 시 `smoke.json`과 화면 캡처를 남깁니다. 로그인 이후 모든 업무 처리나 언어 모델의 답변 품질을 검증하는 옵션은 아닙니다.

```powershell
& ".\dist-desktop\<빌드시간>\Onbitnuri-win32-x64\Onbitnuri.exe" --smoke-test
```

이미지는 Vite가 실제 번들에서 참조하는 자산을 포함합니다. `public/`은 통째로 복사하지 않고 빌드된 HTML·JS·CSS 등에 경로가 있는 파일만 복사합니다. 동적으로 조합하는 경로는 `desktop/public-assets.json`의 `include`에 상대 경로를 명시하세요. 포함·제외 목록과 누락된 법령 자료는 `resources/build-manifest.json`에 기록됩니다. 제출 기록에 연결된 PDF와 분류 규칙에서 참조하는 법규 PDF는 별도로 포함합니다.

개발 PC별 경로·모델 설정을 유지하려면 Git에서 제외되는 `desktop/runtime.local.json`에 `python`, `ollama`, `classifierModel`, `chatModel`을 지정할 수 있습니다. DB 프로필은 이 파일로 덮어쓰지 못하며 빌드 옵션을 따릅니다. 오류 로그는 `%APPDATA%/OnbitnuriDemo/<debug 또는 demo>/desktop.log`에 남습니다.

## Model packages

- `prediction_agent/`: dashboard population and attendance prediction, including datasets and caches.
- `classifier_agent/`: Qwen PDF extraction, rule verification and persisted document review API, served under `/classifier-api`.
- `RAG/`: legal chatbot API, served under `/rag-api`.

The business API, classifier API, and RAG API run together in the main FastAPI process on port 8002. The dashboard API uses `prediction_agent.cache`.
See [prediction setup](prediction_agent/README.md) and [classifier setup](classifier_agent/README.md).

## 통합 개발 환경 실행 (Windows PowerShell)

**문서 AI 분석에는 8002 백엔드와 별도로 Ollama 서버가 실행 중이어야 합니다.** Ollama는 Python 패키지가 아닌 외부 실행 프로그램이므로 `pip install -r requirements.txt`만으로 설치되지 않습니다. 각 작업자의 PC에서 아래 준비를 진행하세요.

### 최초 설치 및 브랜치 변경 후 의존성 갱신

1. [Ollama 설치 페이지](https://ollama.com/download)에서 운영체제에 맞는 프로그램을 설치하고 새 터미널을 엽니다.
2. 저장소 루트에서 다음 명령을 실행합니다. 기존 `.venv`가 있다면 생성 명령은 생략합니다. 브랜치 병합 후에는 의존성 설치 명령을 다시 실행합니다. 이 목록에는 classifier와 RAG 패키지도 포함됩니다.

```powershell
cd .\backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
```

### 실행 순서

1. Ollama 실행 상태를 확인합니다.

```powershell
Invoke-RestMethod http://127.0.0.1:11434/api/tags
```

연결되지 않으면 Ollama 앱을 실행하거나 **별도 터미널**에서 아래 명령을 실행한 채 유지합니다. 이미 실행 중이면 중복 실행하지 않습니다.

```powershell
ollama serve
```

2. 다른 터미널에서 문서 분석 모델을 다운로드합니다(최초 1회). `ollama list`에 해당 모델이 있으면 다운로드는 생략할 수 있습니다. 모델 파일은 Git에 포함되지 않으므로 각 PC에 설치해야 합니다.

```powershell
ollama pull qwen3:4b-instruct
ollama list
```

3. `backend` 폴더에서 통합 백엔드를 실행합니다. 문서 분석 작업 큐를 위해 단일 worker로 실행합니다.

```powershell
.\.venv\Scripts\python.exe -m uvicorn user.app.main:app --host 127.0.0.1 --port 8002
```

4. 별도 터미널의 `frontend` 폴더에서 화면을 실행합니다.

```powershell
npm install
npm run dev
```

| 구성 | 기본 주소 / 설정 |
| --- | --- |
| 통합 백엔드 | `http://127.0.0.1:8002` (문서 API: `/classifier-api`, 법령 챗봇: `/rag-api`) |
| Ollama | `http://127.0.0.1:11434` — 백엔드와 별도 프로세스 |
| 문서 분석 모델 | `qwen3:4b-instruct` |
| 프론트엔드 | `npm run dev`가 출력하는 주소 |

문서 분석의 `OLLAMA_URL` 기본값은 `http://127.0.0.1:11434`, `CLASSIFIER_MODEL` 기본값은 `qwen3:4b-instruct`입니다. 변경할 때는 백엔드를 시작하는 터미널에 환경 변수를 설정합니다(classifier는 `.env`를 자동으로 읽지 않습니다). 별도 classifier 서버(8001/8003)는 실행하지 않습니다.

법령 챗봇의 생성 모델은 문서 분석 모델과 별도 설정입니다. `RAG/.env`의 `OPENAI_MODEL`에 지정한 모델도 설치하세요(예: `ollama pull qwen3:4b-instruct`). 두 기능은 같은 Ollama 서버를 사용할 수 있습니다. 자세한 설정은 [RAG 안내](RAG/README.md)를 참고하세요.

Ollama가 꺼져 있거나 지정 모델이 없으면 8002 서버가 실행되어도 문서 AI 분석은 실패합니다. 연결 오류는 위 `/api/tags` 요청으로, 모델 누락은 `ollama list`로 확인하세요.

## Installation Steps
1. sudo apt update
2. sudo apt install python3 python3-pip python3-venv -y
3. Check the Python version: `python3 --version`
4. Create and activate the virtual environment:

```bash
python3 -m venv venv
source venv/bin/activate
```

5. Install the backend dependencies:

```bash
python -m pip install -r requirements.txt
```

## Add Assignment Test Data
기존 데이터를 지우지 않고 전입·전투편성 테스트 인원 60명을 추가하려면 backend 디렉터리에서 실행합니다.

```bash
sqlite3 project_ai_tf.db < sql/sample_transfer_60.sql
```

샘플 군번은 `26-TEST-001`부터 `26-TEST-060`까지이며, 모두 미배정 상태로 생성됩니다. SQL은 `INSERT OR IGNORE`를 사용하므로 여러 번 실행해도 중복되지 않습니다.

## 단일 업무 DB

- 업무 데이터는 선택한 업무 DB 한 파일에 있습니다(기본 디버그 `backend/project_ai_tf.db`, 데모 `backend/project_ai_tf_demo.db`): 인원·편성·훈련·보류/연기·전입·고발장, 업무일지(`worklog_*`), AI 서류 제출(`submissions`), 출국자/귀국자(`travel_record`), 부대 일정(`unit_schedule`). 두 파일은 환경별 데이터 사본이며 기능별로 나눈 DB가 아닙니다. 새 기능도 별도 SQLite 파일을 만들지 말고 `user.app.database.Base`/`get_db`를 사용합니다. 서류 원본 PDF만 `classifier_agent/data/`에 파일로 둡니다. 데스크톱 앱의 업무일지는 재실행 후에도 보존하도록 해당 프로필의 `archives/worklogs.sqlite3`를 별도로 사용합니다.
- 예전 `worklogs.sqlite3`·`classifier_agent/data/submissions.sqlite3`·`unit_schedules.db`가 있으면 서버를 끈 상태에서 `backend`에서 `.\.venv\Scripts\python.exe merge_databases.py`를 한 번 실행합니다. 모든 파일을 `db_backups/<시각>/`에 백업한 뒤 행을 복사하고 검증하며, 다시 실행해도 안전합니다. 확인 후 예전 파일은 지워도 됩니다.
- 출국자/귀국자 상태는 인원 상태와 연결됩니다: 국외 체류 중이면 `overseas`(국외 체류), 보류를 확정하면 `보류`, 귀국·해소하면 출국 전 상태로 복원합니다(그 사이 다른 사유로 바뀐 상태는 유지). 상태는 직접 고르지 않고 입력한 날짜와 확정한 처리로 정해집니다. 변경마다 권한 확인·인원 상태 변경·훈련 재계산·감사 기록을 한 트랜잭션으로 처리하고, 성공하면 업무일지에도 기록합니다.
- 연기·보류는 `/travel-records/overview`의 '처리할 일'을 승인권자가 확정할 때만 반영합니다(14일 합산·365일, 외항선원 90일, 국제선 조종사·승무원). 규칙은 `user/app/services/travel_rules.py`에 있고, 합산 시 국내 체류일 포함 여부 등은 담당 부서 확인이 필요합니다. 증빙 첨부파일은 Git에서 제외되는 `travel_files/`(`TRAVEL_FILES_DIR`)에 저장합니다.

## Training Recalculation

화면 조회·집계의 중복 계산 방지 구조와 검증 명령은 [서비스 문서](user/app/services/README.md)를 참고하세요.

Annual training results are rebuilt from source records by the service layer. The rebuild keeps obligation year separate from calendar training year, stores per-type carryover and round state separately, and writes an audit diff. It does not infer an absence from an overdue session. An absence requires confirmer metadata. Some general training routes still use the development role bypass described above; they do not all require a verified bearer session. Overdue sessions remain unconfirmed and appear in the training-review list.

The SQLite initializer applies additive migrations and creates the status-policy table. It does not delete or reseed the active database. Admin endpoints are `POST /reservists/training/recalculate/{military_number}`, `POST /reservists/training/recalculate-all`, `GET /reservists/training/status-policies`, and `PATCH /reservists/training/status-policies/{status_key}`. The Jan 1 rollover runs through the existing scheduled background loop and has a database year marker.

### Training Schedule and Results

The education-training workflow has separate schedule, roster assignment, and result-confirmation steps. A multi-day event has one education record per reservist; session dates are schedule details, not separate attendance results. Scheduled events can be moved or cancelled until any roster result is confirmed; moves update linked roster dates and are audited. Assignments do not create results, and overdue sessions are review work items rather than automatic absences. Result batches are atomic and idempotent, and stale edits require reloading before confirmation. Approved postponements can reverse a confirmed absence and recalculate the round state; the next round still requires an explicit roster assignment.

계정 역할은 `viewer`(감사실), `scheduler`(상근예비역), `approver`(동대장)입니다. 로그인은 `POST /auth/login`이며 발급된 bearer token을 `Authorization: Bearer <token>`으로 전달합니다. 계정 생성·비밀번호 재설정의 현재 최소 길이는 8자입니다.

[디버그 계정 초기화](#디버그데모-db) 후에는 가져온 계정으로 로그인합니다. `POST /auth/bootstrap`은 localhost 요청이며 계정 테이블이 완전히 비었을 때만 첫 동대장 계정을 생성하고, 기존 계정이 하나라도 있으면 거부합니다. 일반 역할 의존성은 위의 개발용 우회가 남아 있으므로 운영 권한 보장이 아닙니다.

교육훈련 계정·업무 API는 위의 통합 백엔드(8002)를 사용합니다.

| Setting | Default | Behavior |
| --- | --- | --- |
| `TRAINING_RESULT_GRACE_DAYS` | `7` | 미확정 예정 훈련을 기한 경과로 표시하기까지의 유예일. 없으면 `TRAINING_OVERDUE_GRACE_DAYS`를 사용합니다. |
| `EARLY_DISMISSAL_COUNTS_HOURS` | `true` | When true, `조기퇴소` requires positive hours and contributes them to recalculation; when false it requires zero hours. Confirm the applicable directive before operational use. |

훈련결과 CSV 가져오기는 선택한 훈련일정 단위입니다. `GET /reservists/training-schedules/{id}/results-template.csv`로 양식(UTF-8 BOM, 열: 군번, 결과, 인정시간, 시간 초과 허용, 메모)을 받고, `POST /reservists/training-schedules/{id}/results-import/preview`로 올리면 백엔드가 군번을 그 일정 명단과 맞춰 **초안만** 돌려줍니다(DB·감사 기록 변경 없음). UTF-8(BOM 포함)과 CP949를 읽고 1MB·2000행을 넘으면 거부하며, 명단 밖·중복·잘못된 값·인정시간 초과(연간 잔여시간과 일정 상한 중 작은 값) 행은 검토 목록으로 보고합니다. 연기·보류 결과는 기존 규칙대로 승인된 연기 기록이 연결되어야 합니다. 저장은 기존 `bulk-confirm` 한 트랜잭션으로 처리되고 사람별 감사 기록에 `input_source`(`csv`/`manual`)가 남습니다. 양식·가져오기·저장은 로그인한 scheduler 이상만 가능합니다. 내보내는 CSV에서 `= + - @`로 시작하는 칸은 수식으로 실행되지 않도록 앞에 `'`를 붙입니다. There is no automatic-absence setting: staff confirmation is required to record an absence.

편성인원목록의 연차별 결과 정정은 `POST /reservists/training-results/people/{군번}/preview` → `.../confirm`을 사용합니다. 두 요청 모두 실제 로그인한 scheduler/approver가 필요하며 입력은 `idempotency_key`, 기존 `TrainingResultEntry` 한 건인 `entry`, `correction_reason`, 저장 시 `preview_token`입니다. 다른 인원의 기록은 거부하고 과거 훈련연도/복무연차에는 정정 사유가 필수입니다. 결과 상한, 승인된 연기/보류 연결, 불참 정정 권한, 종료/취소 일정 잠금은 기존 `confirm_result_batch` 그대로입니다.

미리보기는 읽기 트랜잭션의 SQLite를 **메모리에만 복사**하여 공통 결과 서비스와 `training_planning`을 실행합니다. 원본 훈련/이월/연간 이력/감사 행은 쓰지 않습니다. 현재 연도 시간, 다음 연도 예상 이월, 후속 연차와 생성·변경·삭제 행을 반환하며 생성/재계산 시각은 실제 저장 시각으로 표시합니다. 저장은 `BEGIN IMMEDIATE` 안에서 관련 인원 입력·일정·정책, 요청·사용자·역할·날짜와 예상 행을 다시 비교합니다. 변경되면 409이며, 실제 행 차이가 미리보기와 다르면 전체 롤백합니다. 기존 결과 감사에 `source: 훈련현황`, `correction_reason`이 추가되고 재시도는 동일 키로 중복 저장하지 않습니다. 이 정정 경로는 기록 생성/삭제나 일정/연차 메타데이터 수정 기능이 아닙니다.

Roster assignment currently records a pending notification state, but there is no delivery channel or reservist contact/account mapping configured. No notification is sent; define the approved delivery channel and recipient source before enabling delivery. The configured early-dismissal rule, Type I conversion, deferral-counter scope, and prosecution thresholds must be verified against current authoritative policy before operational use.

| Setting | Default | Status |
| --- | --- | --- |
| `TRAINING_OBLIGATION_YEAR_END_MONTH` / `TRAINING_OBLIGATION_YEAR_END_DAY` | `12` / `31` | Configurable; Dec 31 is the specified default. |
| `TRAINING_OVERDUE_GRACE_DAYS` | `7` | `TRAINING_RESULT_GRACE_DAYS`가 없을 때 사용하는 유예일 별칭. |
| `TRAINING_ROLLOVER_ENABLED` | `true` | Configurable. The job runs on Jan 1 (Korea-local calendar date). |
| `TRAINING_TYPE1_DEFERRAL_CONVERTS_TO_TYPE2` | `true` | **UNVERIFIED** legal/business rule; set `false` to retain Type I. |
| `TRAINING_LEGACY_SERVICE_YEAR_FALLBACK` | `true` | **UNVERIFIED** compatibility rule for people without a discharge/s소집해제 date. Set `false` to emit `NEEDS_REVIEW`. |
| `TRAINING_OVERSEAS_HOLD_MIN_DAYS` | `365` | Configurable minimum; shorter approved cases are treated as deferrals. |
| `TRAINING_ILLNESS_HOLD_MIN_DAYS` | `180` | Configurable minimum; shorter approved cases are treated as deferrals. |
| `TRAINING_HOLD_RESOLUTION_GRACE_DAYS` | `14` | Configurable reporting window after the hold end date. |
| `TRAINING_MOBILIZATION_DEFERRAL_LIMIT` | `2` | Configurable warning threshold; never blocks saving. |
| `TRAINING_GENERAL_DEFERRAL_LIMIT` | `6` | Configurable warning threshold; never blocks saving. |
| `TRAINING_DEFERRAL_COUNTER_SCOPE` | `reserve_period` | **UNVERIFIED** scope; `calendar_year` is also supported. |
| `TRAINING_MOBILIZATION_DEFERRAL_REASONS` | work, exam, planned overseas travel, vocational school, major event tokens | Configurable comma-separated reason/category match tokens. |

Status behavior is configurable in `training_status_policy`; defaults are inserted with `INSERT OR IGNORE`, so administrator-edited rows are preserved. Unknown statuses and missing student semester data produce `NEEDS_REVIEW`. Semester completion is not currently sourced from school records; staff can enter verified annual status with `PATCH /persons/{military_number}/annual-status/{service_year}` (`mobilization_status` and `semester_completed`). The Type I conversion default and deferral-counter scope remain unverified and must be confirmed against applicable policy before production use.

## Run Law Chatbot (RAG, Windows PowerShell)

화면 오른쪽 위 **법령 챗봇**은 통합 백엔드의 `/rag-api` 경로에서 제공됩니다. 앞의 **통합 개발 환경 실행** 순서를 따르면 되며 별도 포트나 RAG 서버는 필요하지 않습니다. 시작 시 임베딩 모델을 불러오며 준비 상태는 아래 상태 API에서 확인합니다.
- 답변 생성에는 Ollama가 실행 중이어야 합니다. 모델은 `backend\RAG\.env`의 `OPENAI_MODEL`에서 정합니다 (예: `ollama pull qwen3:4b-instruct`). Ollama가 없으면 관련 조문 검색만 동작합니다.
- 가상환경 준비, 법령 추가, 인덱스 재생성은 [`RAG/README.md`](RAG/README.md)를 참고하세요.
- 상태 확인: <http://127.0.0.1:8002/rag-api/api/status>.

> `Index is out of date` 오류는 법령 데이터와 인덱스가 맞지 않는다는 뜻입니다. `backend\RAG`에서 `python -m scripts.build_index`로 현재 데이터에 맞게 다시 생성하세요. 생성 LLM(`OPENAI_MODEL`)과 검색용 임베딩 모델(`RAG_EMBEDDING_MODEL`)은 별도 설정입니다.

## Run Work Chatbot (업무 Copilot)

화면의 **업무 챗봇**도 통합 백엔드(`/copilot`)가 처리합니다. 자주 쓰는 요청은 규칙으로 처리하고, 나머지는 Ollama의 LLM이 도구를 골라 처리하며, 숫자·문장은 항상 DB와 고정 양식에서 만듭니다. 데이터 변경은 제안 카드의 [승인]을 눌렀을 때만 일어나고 변경 기록에 남습니다.

| 기능 | 예시 질문 |
| --- | --- |
| 결재 대기 신청 목록·서류 상태 (+관련 법령) | `결재 대기 목록 보여줘`, `서류가 빠진 연기 신청은?` |
| 보고서 초안 | `오늘 현황 보고용으로 정리해줘` |
| 기간별 수정 인원 | `오늘 수정한 인원`, `이번 주 자동편성한 인원`, `결재한 인원` |
| CSV 내보내기 (Excel에서 바로 열림) | `서류 미비자 엑셀로 줘`, `교육 미달자 엑셀로 줘`, `이 명단 엑셀로 줘` |
| 첫 화면 | 오늘 확인할 일, 지난번에 승인하지 않고 둔 제안, 자주 쓰는 요청 |

- **보고서 양식:** `user/app/copilot/report_template.txt`를 고치면 서버를 다시 켜지 않아도 다음 보고서부터 바뀝니다. 쓸 수 있는 `{자리 표시}`는 파일 맨 위 주석에 있습니다.
- **내보내기 파일:** 서버 메모리에 15분만 두고, 받을 때마다 변경 기록(`copilot.export.download`)에 파일 이름과 건수만 남깁니다(이름·군번은 남기지 않음).
- **메모리:** 사용량은 선택한 모델과 컨텍스트에 따라 달라집니다. `ollama ps`로 현재 모델을 확인하고, 사용하지 않는 모델은 `ollama stop <모델명>`으로 내릴 수 있습니다.

## 봇 실패 기록

업무봇·법령봇이 답하지 못한 질문은 `backend/logs/failures.jsonl`에 한 줄씩 쌓입니다. (git에는 올라가지 않습니다.)

- **언제 쌓이나:** 업무봇이 이해하지 못했거나 오류가 난 경우, 법령봇이 조문을 못 찾았거나 오류가 난 경우, 사용자가 답변 아래 `👎 도움이 안 됐어요`를 누른 경우.
- **개인정보:** DB에 있는 이름·군번과 주민번호·전화번호 모양은 `[이름]` `[군번]` 등으로 가린 뒤 저장합니다.
- **모으는 법:** 자동 업로드는 없습니다. 각자 이 파일을 보내 주면 `cat a.jsonl b.jsonl > all.jsonl`로 합쳐서 봅니다. (`kind`로 걸러 보세요: `not_understood`, `no_hits`, `error`, `thumbs_down`)
- **위치 바꾸기:** 환경변수 `FAILURE_LOG_PATH`.
