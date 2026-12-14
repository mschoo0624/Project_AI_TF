# Qwen 신청 문서 정보 추출

전자 PDF를 pdfplumber로 읽고, 신청 유형별 명세에 지정된 항목을 로컬
`qwen3:4b-instruct`로 추출한다. 모델 학습·외부 추론 서비스는 사용하지 않는다.
기준 목록은 [specifications/README.md](specifications/README.md)를 참고한다.

## 통합 백엔드에서 사용

Ollama 프로그램 설치와 전체 실행 순서는 [통합 개발 환경 안내](../README.md#통합-개발-환경-실행-windows-powershell)를 따릅니다. Ollama는 Python requirements로 설치되지 않는 별도 프로그램이며, 모델도 각 작업자의 PC에 다운로드해야 합니다.

먼저 Ollama 앱이 실행 중인지 `ollama list`로 확인합니다. 연결되지 않으면 별도 터미널에서 다음 명령을 실행한 채 유지합니다(이미 실행 중이면 생략).

```powershell
ollama serve
```

다른 터미널에서 저장소 루트를 기준으로 실행합니다.

```powershell
cd .\backend
uv pip install --python .\.venv\Scripts\python.exe -r .\requirements.txt
ollama pull qwen3:4b-instruct
# Ollama(11434)를 켜 둔 상태에서 통합 백엔드(8002)를 실행합니다.
.\.venv\Scripts\python.exe -m uvicorn user.app.main:app --host 127.0.0.1 --port 8002
```

문서 API는 통합 백엔드의 `/classifier-api` 경로에서 제공합니다. 기존 가상환경이 있으면 생성은 생략합니다. Linux/macOS는 `Scripts/python.exe` 대신 `bin/python`을 사용합니다. 모델은 Ollama 저장소에 설치되며 Git에 포함하지 않습니다.
환경 변수 `OLLAMA_URL` 기본값은 `http://127.0.0.1:11434`,
`CLASSIFIER_MODEL` 기본값은 `qwen3:4b-instruct`다. Qwen 계열만 지원한다.
환경 변수를 사용하려면 서버를 시작하는 프로세스에 설정한다(.env 자동 로딩 없음).

## API

- 통합 백엔드에서 모든 문서 API 경로는 `/classifier-api` 접두사 아래에 있습니다.
- `GET /classifier-api/application-types`: 신청 유형 ID·라벨·명세 목록.
- `POST /classifier-api/extract-pdf`: multipart `file`(전자 PDF, 최대 20MB), `application_type`(목록의 ID),
  선택값 `applicant_name`(여러 인물 중 신청자 지정).
- 대화형 API 문서: `http://127.0.0.1:8002/docs` (`/classifier-api` 경로 그룹).
- 잘못된 유형/PDF는 422, 용량 초과는 413, 처리 중 요청은 429, 모델 실패는 503.
- 한 프로세스에서 한 문서씩 처리한다. 각 요청의 임시 PDF는 종료 시 제거한다.
  기본 localhost 실행용이며 외부 공개 서비스의 인증은 포함하지 않는다.

CLI도 같은 구현을 사용한다:

```powershell
.\backend\.venv\Scripts\python.exe -m backend.classifier_agent.extraction .\frontend\public\pdfs\old\medical.pdf --application-type postponement.illness -o extraction-result.json
```

출력 파일은 덮어쓰지 않는다. 종료 코드 0은 추출 완료, 2는 확인 필요, 1은 실행 오류다.
단순 PDF 텍스트·표·좌표만 필요한 경우 기존 `pdf_extract` 모듈을 계속 사용할 수 있다.

## 반환 계약과 검증

`fields`의 각 항목에 `value`, `status`, `evidence`, `candidates`, `errors`를 반환한다.
미기재는 `missing`과 null이며 false로 바꾸지 않는다. 명시적 부정은 `explicit_negative`다.
단일값 항목의 여러 페이지에 서로 다른 값이 있으면 `conflicting`으로 표시하고 모든 후보를 남긴다.
부분 날짜 등 근거만 있는 항목은 `unresolved`로 보존한다.
자료형/원문 인용/날짜 정밀도 검사 실패는 `invalid`이며 확정값을 null로 차단한다.
복수 날짜 항목(`dates`, 현재 `exam_date`)은 배열로 반환하고 각 날짜의 근거를 검사한다.
여러 페이지의 시험일은 합치지만 단일 날짜 항목의 상충 처리는 유지한다. 과거 문자열 시험일도
계속 읽을 수 있다. 화면의 시험일 겹침 표시와 적용 기간 제안은 승인 판정과 분리되어 있다.
검증 시 라벨과 값이 별도 셀에 있는 근거는 함께 확인하되, 모든 인용의 문서·페이지와 제공된 `source_id`의 원문 일치를 각각 검사한다. 과거 결과의 `unresolved` 빈 날짜 서식은 원문이 검증된 경우에만 미기재로 읽으며 저장값은 변경하지 않는다. 부분 날짜·상대 날짜는 계속 검토 대상으로 둔다.
날짜 값 없이 `년 월 일`만 남은 빈 양식은 `missing`으로 처리하고 위치 근거는 보존한다. 일부 숫자가 기입된 날짜나 상대적 날짜는 계속 확인 대상으로 남긴다.

근거는 PDF SHA-256 식별자·페이지·원문 인용을 포함한다. 모델은 제공된 셀/문장의
`source_id`를 선택하고 서버가 원문과 bbox/table/row/column을 연결한다. 표에 속하지
않은 문장은 표 좌표가 null이다. `pdf.pages[].sources`에 셀·문장별 원문과 좌표를 보존한다.
바깥쪽 세로선이 없는 서식은 실제 가로선·칸막이로 셀을 복원한다. 회전된 글자는
`rotated_text`로 별도 보존해 SAMPLE 등의 문구가 성명·번호에 섞이지 않도록 한다.
원래 페이지 텍스트·단어·표도 그대로 보존한다.
`model_responses`에는 검토용 원문 응답이 있다. 개인정보가 포함될 수 있으므로
응답은 자동 파일 저장/로그 출력하지 않는다.

검증 규칙의 공통 조건·해당 유형 조건·검토 항목·기간 계산 규칙이 참조하는 문서 항목만 사용한다. `context.*`는
DB·담당자 입력으로 처리하고 AI 추출에서 제외한다. 분기는 아직 별도 필터링하지 않으며
미기재 항목 전체를 승인 필수 요건으로 취급하지 않는다. 페이지별 최대 6000자,
한 페이지의 항목을 묶어서 요청하고 이전 대화를 전달하지 않는다. 코드로 확인된 제목은
모델 요청에서 제외한다. 기본 항목 설명의 중복과 JSON 공백을 줄인다. 모델에 보내는 sources는
id·text·label만 포함한다. kind·box·size는 보내지 않으며 원본 추출 결과의 좌표 정보는 보존한다.
셀/문장을 통째로 묶어 UTF-8 9600바이트 이내 입력으로 나누며 재시도 포함 한도는 10000바이트다.
이는 토큰 수의 직접 측정이 아닌 보수적인 크기 제한이다. 문맥은 16384토큰, 출력은 항목 수에 따라
1024~4096토큰으로 설정해 입력·출력 공간을 확보한다. 실제 입력/출력 토큰 수와 로딩·총 시간은
Ollama 응답을 받아 INFO 로그에 기록한다. 모델은 5분간 메모리에 유지하고 대화 이력은 공유하지 않는다.
단일 셀/문장이 한도를 넘거나 페이지가 6000자를 넘으면 자르지 않고 오류로 반환한다.
JSON 스키마로 출력을 제한하고, 형식·근거 검증이 실패한 항목만 한 번 재시도한다.
재시도 후에도 실패하면 해당 항목은 invalid로 남긴다. 미기재 항목은 재시도하지 않는다.
긴 문서/항목이 많은 유형은 여러 번 추론하므로 오래 걸릴 수 있다.
띄어진 숫자와 줄바꿈은 원문을 보존한 채 검증 시 정규화한다. 완전한 연월일만
날짜로 인정하며, 추출 모델은 진단일을 치료 시작일로 바꾸거나 치료기간으로 종료일을 계산하지 않는다.
시험 접수일은 접수/등록일/신청일 근거를 추가 검사한다.
발행기관이 함께 적힌 하단의 독립된 완전한 날짜도 발급일 근거로 읽는다.
등록번호를 발급기관으로 선택하거나 진단일을 치료 시작일로 선택하는 등 명백한
항목 역할 오류는 차단한다. 이름·기관명·병명 등은 선택한 근거에 실제 값이 있는지도
확인한다. 같은 치료 소견에 여러 기간이 있으면 임의로 하나를 확정하지 않고 검토 대상으로 남긴다.
`consistency_issues`는 검증 단계의 담당자 검토 사유로 전달한다. 현재 표현 차이 검사는
병명의 '염좌'와 치료 소견의 '골절' 조합에 한정하며, 포괄적인 의학적 모순 판정이 아니다.
스캔·빈 페이지가 섞이면 `needs_review`다. 인용 일치는 의미적 정확성을 보장하지 않는다.
같은 페이지에서 복수 인물·상충 정보가 있으면 모델이 놓칠 수 있어 담당자 검토가 필요하다.

추출 API는 **1단계 읽기와 2단계 추출**이며 `eligibility_decision`은 항상 null이다.
**3단계 검증**은 별도 `/verify` API에서 수행한다. [검증 API 안내](VERIFICATION.md)를 참고한다.
문서 진위는 자동 판정하지 않는다. 프런트엔드의 서류 AI 판정·검토함·명부는 새 제출 저장소를 사용한다.
담당자 승인·반려는 업무 백엔드와 새 제출 저장소에 반영하며 검증 결과와 별도로 보존한다.
분류 서비스는 통합 백엔드(8002)의 `/classifier-api`에서 제공한다. 구형 저장소의 코드·제출 기록을 가져오는 경로는 없다.

## 제출·프런트엔드 연결

- 통합 백엔드 8002와 Ollama 11434를 실행한다. 별도 Qwen API 서버는 필요하지 않다.
- Vite `/api`, `/classifier-api`, `/rag-api` 요청은 모두 8002로 전달한다. 운영 배포에서도 같은 역방향 프록시가 필요하다.
- `POST /submissions`: multipart file/application_type/military_number/applicant_name. 원본 PDF와 접수 기록을 저장한 뒤 202로 즉시 반환한다. 분석은 서버 작업 큐에서 순서대로 진행한다.
- 분석 상태: `queued`/`analyzing` → `completed` 또는 `failed`/`cancelled`. 완료된 문서만 검토함에 표시한다. 서버 재시작으로 중단된 작업은 `failed`로 남기며 다시 분석할 수 있다. 이 로컬 작업 큐는 Uvicorn 단일 worker로 실행한다.
- 분석 중 취소 여부 확인은 DB에서 상태와 작업 ID만 조회한다. PDF 본문·모델 응답을 다시 읽거나 검토용 좌표를 보정하지 않는다. 원본 PDF 다운로드와 페이지 이미지 요청도 검토 좌표 보정을 생략하며, 상세 검토 응답에서는 기존 보정을 적용한다.
- `POST /submissions/{id}/cancel`, `/retry`: 분석 취소 및 실패 작업 재시도. 취소 상태는 즉시 저장하며, 이미 진행 중인 Qwen 요청은 응답 종료 후 결과를 버리고 후속 호출을 중단한다.
- `POST /submissions/{id}/reanalyze`: 완료된 원본을 다시 분석한다. 검토함에는 기존 문서를 유지하되 작업 중 확인·결정은 차단하고, 완료 후 체크 항목을 다시 확인한다. 이미 저장된 최종 승인·반려는 자동 취소하지 않는다. 작업 식별자로 취소된 이전 응답이 새 작업 결과를 덮어쓰는 것을 막는다.
- `BUSINESS_API_URL`(기본 `http://127.0.0.1:8002`)은 분석 후 성명으로 대상자를 연결하고 DB 본인 정보로 재검증할 업무 API 주소다. 연결 실패 시 완료 문서는 유지되며 화면에서 군번으로 연결할 수 있다.
- `GET /submissions?summary=true`: 목록용 메타데이터와 문서명·문서번호·발급일·관찰된 직업만 조회한다. PDF 본문·좌표·모델 응답·전체 검증 결과는 제외하며 선택한 문서는 `GET /submissions/{id}`로 조회한다. 기존 `GET /submissions` 응답은 유지한다. 원본은 `GET /submissions/{id}/pdf`로 조회한다.
- `POST /submissions/{id}/verify`: 저장된 추출 결과를 검증하며 결과와 확인 정보를 저장한다.
  화면은 DB 본인 정보를 사용하는 업무 백엔드 `/postponements/verify`를 통해 호출한다.
- 승인·반려는 업무 백엔드 `/postponements/{id}/approve|reject`에서 처리한다.
  검증 결과가 부족/검토 필요여도 담당자가 최종 판단할 수 있지만, 승인하려면 해당 유형의 근거 체크 항목을 전부 확인해야 한다. 승인 적용 기간과 최신 검토 revision을 전달하며, 신청·제출 상태는 같은 DB 트랜잭션으로 저장한다. 승인 취소도 함께 `revoked`로 반영한다. 분류기 `/decision`은 미연결 문서의 반려만 지원하며 직접 승인은 차단한다.
- 처리 완료 문서는 `PATCH /postponements/submissions/{id}/decision`으로 결과를 수정한다. `decision`(`approved`/`declined`), 최신 `review_revision`, 전체 `review_checks`, `note`, 비어 있지 않은 `change_reason`을 보낸다. 승인에는 `start_date`·`end_date`와 선택적인 `education_record_id`도 필요하다. 승인·반려 전환, 비고·체크·적용 범위 변경을 한 번에 저장하며 승인 요건·대상 훈련·검토 버전을 다시 검사한다. 변경 사항이 없으면 422, 분석 중이거나 다른 수정이 먼저 저장되면 409다.
- 최초 결정·승인 취소·결과 수정 이력은 같은 제출 JSON의 `decision_history`에 추가한다. 처리 시각(UTC), 세션에서 확인한 처리자, 수정 사유와 변경 전후 결과·비고·기간·훈련·체크 상태를 보존한다. 신청 상태와 훈련 재계산까지 같은 트랜잭션이므로 실패하면 이력도 저장하지 않는다. 상세 응답에는 이력이 있고 요약 목록에는 포함하지 않는다. 기존 완료 문서는 남아 있는 상태·날짜·내용을 `legacy: true`로 보존하며, 저장되지 않았던 과거 이력이나 처리자를 추정하지 않는다.
- 결과 수정은 현재 업무 승인 API의 권한 정책을 따른다. `require_approver`는 현재 개발용 우회 상태이므로 인증이 강제된 서비스로 간주하면 안 된다. 로그인 요청의 실제 세션 계정을 처리자로 기록하고, 무인증 요청은 처리자 `null`로 남긴다. 요청 본문으로 처리자·이력을 지정할 수 없다.
- 업무 백엔드 `GET /api/postponements/submissions/{id}/review-context`는 `period_suggestion`에 문서 기반 시작일·종료일, 계산 근거·관련 조항·경고·PDF 근거를 반환한다. [periods.py](periods.py)가 기존 검증기의 원문 근거 검사를 재사용하고, 유형별 `period` 규칙을 계산한다. 조회는 모델 호출·승인·DB 변경을 하지 않는다. 시작일은 사유별 법령 기준이며, 원서 제출일이 필요한 유형은 접수 시각의 한국 날짜를 사용한다. 처리일·발급일·고정 시연 훈련일로 일괄 대체하지 않는다.
- `period_suggestion.date_evidence.start_date`·`end_date`는 각각 `value`, `basis`, `evidence`, `fields`로 선택된 날짜의 계산 설명과 해당 PDF 근거만 반환한다. 장기질병 시작일은 한국시간 접수일(`created_at`, PDF 근거 없음), 종료일은 문서에 명시된 치료 종료일 또는 치료 소견의 기산점과 기간에 연결한다. 시험 연기는 사용자 운영 정책에 따라 원서 접수일 미기재 시 연기 신청일(`created_at`, 한국시간)을 수정 가능한 시작일 초깃값으로 사용하며, 원서 접수일 추출값과 자격 검증 입력은 그대로 유지한다. 원서 접수일의 상충·잘못된 근거를 신청일로 덮지 않는다. 미확정·충돌 날짜에는 선택 근거를 표시하지 않는다.
- 종료일이 없거나 근거가 충돌하면 임의의 연말·1년 뒤 날짜를 만들지 않는다. 명시적 기간은 시작일을 포함해 계산하고 개월·년은 달력 기준으로 계산한다. 질병 치료기간의 별도 시작기점이 없을 때 진단일을 사용하는 것은 추출값 변경이 아닌 제23조에 따른 기간 제안이다. 특수 분기·자격 요건·최종 승인은 담당자가 확인한다. 새 기간 필드를 과거에 추출하지 않은 문서는 재분석해야 한다.
- `GET /submissions/{id}/training-overlap`은 화면용 날짜 비교다. 양쪽 날짜에 PDF 근거가 있는 완성된 기간 제안도 비교하며, 미확정·상충 기간과 시스템 신청일을 사용한 기간은 제외한다. 자격 판정·승인 입력·저장된 훈련 정보를 변경하지 않는다.
- `PATCH /submissions/{id}/review-checks`: 근거 항목별 확인 상태를 저장한다. revision으로 오래된 화면의 덮어쓰기를 차단하며 본인 연결·재검증 후에는 체크를 초기화한다. 최종 승인 시 서버에서도 모든 항목을 검사한다.
- 추출 명세·검증 규칙 JSON은 파일 수정 시각·크기를 기준으로 캐시를 갱신한다. 호출별 복사본을 사용하므로 한 요청의 변경이 다른 요청의 규칙에 반영되지 않는다.
- `GET /submissions/{id}/pages/{page}/image`: 원본 페이지 PNG. pdfplumber의 기존 렌더링 의존성을 사용하며, 원본 PDF 좌표에 맞춰 프런트엔드에서 근거 영역을 표시한다.
- 발병일·발급기관·의사 정보는 필드 명세의 `extraction: layout`에 따라 PDF 표/라벨에서 직접 읽는다. Qwen 요청 항목에는 포함하지 않는다. 명확하지 않은 값은 미확인으로 남긴다.
- `POST /submissions/{id}/request-confirmation`: 확인요청 의견 저장. 외부 알림 발송은 하지 않는다.
- 저장 위치: 제출 기록은 업무 DB(`backend/project_ai_tf.db`)의 `submissions` 테이블, 원본 PDF는 `classifier_agent/data/`에 저장한다. PDF 폴더는 `CLASSIFIER_DATA_DIR`, 제출 기록 DB는 `CLASSIFIER_DB_PATH`(테스트용)로 변경할 수 있으며 PDF는 Git에서 제외된다.
  `/extract-pdf`는 기존처럼 임시 처리이며 `/submissions`만 영구 저장한다.

분석할 PDF는 현재 업로드 API에 직접 제출한다. 분석은 해당 PDF와 지정한 신청 유형을 사용한다.

개발 서버 초기화와 EXE 빌드에서는 홍길동의 질병 연기와 홍진호의 시험 연기 신청 예시를 한 건씩 준비한다. `frontend/public/pdfs/보류연기자예시/홍길동.pdf`·`홍진호.pdf`의 실제 Qwen 추출 결과를 재사용하고 규칙 검증만 수행하므로 초기화 때 모델을 호출하지 않는다. 같은 성명·신청 유형·PDF 해시의 기존 제출을 재사용하여 예시를 추가로 만들지 않는다. 제공 DB는 두 건 모두 분석 완료·승인 대기로 준비하며, 이후 담당자의 처리 결과는 재시작 때 유지한다. 자료와 등록 방식은 [백엔드 예시 안내](../README.md#연기-신청-예시)를 참고한다.

개발 서버는 기본 `DB_STARTUP_MODE=initialize`로 DB 구조를 준비한다. EXE는 빌드에서 준비한 DB에 `DB_STARTUP_MODE=validate`를 사용하며, 제출 저장소의 연결 시 테이블 생성도 수행하지 않는다. 구조가 부족한 DB는 자동으로 보정하지 않는다.

스캔본은 OCR을 하지 않으므로 읽기 불가 상태로 저장되며 Qwen 추론은 수행하지 않는다.
3단계에서는 읽을 수 있는 근거가 전혀 없으면 ‘근거 부족’으로 판정한다.

## 검증

```powershell
backend/.venv/Scripts/python.exe -m pytest backend/tests/classifier -q
```

[Qwen 평가 실행기](evaluation/README.md)는 운영 구현과 분리된 고정 입력 평가용이다.

자동 테스트는 모의 모델 응답과 임시 저장소를 사용한다. 실제 Ollama 추론이나
업무 DB 변경 없이 PDF 좌표, 추출 근거, 검증 규칙, 제출·검토 상태 전이를 검사한다.
