# 신청 유형별 추출 명세 (초안)

제공된 별표 5·6·7을 2단계 AI 정보 추출용 목록으로 정리했다. 추출 API는 이 목록을 사용하며, 3단계 검증 조건과 유형별 적용 기간 제안은 `verification_rules.json`에 정의한다. 기간 제안에는 2026.10.14. 시행 훈령의 확인한 조항을 별도로 표시하며, 이 작업으로 기존 자격 검증 규칙 전체의 현행성을 확정하거나 자동 승인하지 않는다.

## 파일

- `common_fields.json`: 검증 규칙이 참조하는 필드 정의, 분류용 필드 묶음, 결측·근거·충돌 처리, 외부 DB 항목.
- `build_verification_rules.py`: 모든 유형의 자격 규칙과 기간 제안 규칙 생성. 생성된 `verification_rules.json`을 공통 검증기와 기간 계산기가 읽는다.
- `statutory_hold.json`: 법규보류 18개 묶음. 관련 직종을 함께 묶었으므로 원문 글머리 수와 같지 않다.
- `policy_hold.json`: 방침보류 40개 유형. 철도 등 직무별 하위 분기는 설명에 보존했다.
- `postponement.json`: 연기 10개 유형과 분기·구비서류 목록.
- `sources.json`: 기준 PDF와 SHA-256. 파일 변경 시 명세 재검토에 사용한다.
- [Qwen 추출 구현 및 설치](../README.md).
- [3단계 검증 API·조건·적용 범위](../VERIFICATION.md).

## 읽는 방법

### 생년월일의 대체 근거와 추출 의존성

분류 규칙의 날짜 식별항목은 `subject_birth_date`로 통일한다. 원문 생년월일과 주민등록번호는 각각 추출하며, `subject_birth_date.source_fields`에 `patient_resident_number`를 선언하여 주민번호가 규칙에 직접 등장하지 않아도 추출·필드 정리 대상에서 빠지지 않게 한다. 기존 저장 데이터 호환을 위해 주민번호 필드 키는 유지하지만 모든 유형의 신청 대상자에게 적용한다. `selected_fields`와 규칙 재생성기가 같은 의존성 확장 함수를 사용한다.

검증 단계에서 원문 근거를 검증한 후 날짜를 연결한다. 뒷자리 첫 숫자가 있으면 세기를 계산하고, 앞 6자리만 있거나 뒷자리가 가려졌으면 `??YY-MM-DD`로 세기 미확인을 보존하여 연·월·일 대조에 사용한다. 세기가 없는 날짜만으로 나이 계산은 하지 않는다. 둘 다 있으면 모든 근거를 유지하며 불일치·잘못된 날짜·유효하지 않은 근거는 담당자 검토 경고를 표시한다. 원문 추출값은 덮어쓰지 않으며 생년월일로 주민번호를 생성하지 않는다.

이 변경은 재분석 또는 재검증부터 적용된다. 과거에 추출하지 않은 주민번호를 얻으려면 문서를 재분석해야 한다. 추가 모델 호출 없이 연결하되, 추출 요청에는 대체 근거 필드가 포함된다.

신청 유형 ID로 `verification_rules.json`의 공통 규칙과 해당 유형의 `checks`를 선택한다.
유형에 `common`이 있으면 최상위 공통 규칙을 대체한다(진단서 본인 확인 등).
공통 규칙·`checks`·`review_items`·`period`·`comparison_checks`에서 중첩된 `children`을 포함해 `fields`를 수집하고 `context.*`를 제외한 항목만 추출한다.
`supporting_fields`는 담당자 확인에 제시할 원문 항목이다. 미기재만으로 필수 요건 실패로 보지는 않지만, 근거 오류·충돌이 있으면 검토로 남긴다.
항목의 이름·자료형·설명은 `common_fields.json`에서 가져온다. `field_groups`는 분류용이며,
같은 묶음에 있더라도 해당 유형의 검증 규칙에서 참조하지 않으면 요청하지 않는다.
`manual` 규칙이 담당자 확인용으로 참조하는 항목도 사용 항목으로 유지한다.
규칙이 참조하는 항목 정의가 없으면 오류를 반환하며 조용히 누락하지 않는다.

`dates`는 날짜가 여러 개 기재될 수 있는 항목의 자료형이다. 현재 `exam_date`가 사용하며,
모델은 명시된 모든 시험일을 날짜 배열로 반환한다. 각 날짜에 원문 근거가 있어야 하며,
검증된 날짜는 페이지별 결과를 합쳐 정렬·중복 제거한다. 기존 단일 문자열 시험일은 읽을 때
원소 하나의 배열로 해석한다. 다른 `date` 항목의 서로 다른 값은 계속 상충으로 처리한다.
`comparison_checks`는 화면의 날짜 비교용 규칙이며 추출 항목 수집에는 포함하되 자격 판정에는 포함하지 않는다.

`branches`와 `extraction_notes`는 분기 설명이며 실행 가능한 AND/OR 규칙이 아니다. 신청 하위유형이 주어지면 관련 분기만 추출한다. 하위유형이 없으면 그 신청 유형 내부의 모든 관련 항목을 추출하고 3단계에서 분기를 검사한다. 필드가 많으면 문서·필드 묶음 단위로 나누되, 각 호출에 공통 식별 정보와 필요한 원문을 전달한다.

`review_items`에는 담당자가 확인할 항목과 원문 필드를 정의한다. 해당 필드도 추출 대상에 포함하되,
`extraction: layout`은 표·라벨에서 직접 읽으며 언어모델에 요청하지 않는다.
발급·작성일과 수술일·부상일은 명시된 표·라벨을 직접 읽으며, 기간을 설명하는 치료 소견은 원문을 그대로 보존한다.
치료 시작·종료일은 문서에 완전한 날짜로 명시된 경우만 추출한다. 치료 일수·주·개월을 모델이 날짜로 환산하지 않는다.
현재 항목 수와 모델 요청 여부는 아래의 `selected_fields` 예시로 조회한다.
현재 규칙이 참조하지 않는 필드 정의는 제거한다.

현재 `selected_fields`로 확인한 항목 수는 다음과 같다. Qwen 대상 중 문서명처럼 코드로 먼저 확인한 값은 실제 모델 요청에서 제외한다.

| 유형 | 전체 | Qwen 대상 | 표·라벨 직접 읽기 |
| --- | ---: | ---: | ---: |
| 질병 연기 | 22 | 12 | 10 |
| 장기질병 보류 | 22 | 12 | 10 |
| 심신질환 병역변경 | 14 | 7 | 7 |
| 시험 연기 | 8 | 8 | 0 |

### 적용 기간 제안

68개 유형 각각의 `period`에는 `basis`, `provision`, `source_url`, `effective_date`, `order_number`,
`warnings`, `children`이 있다. 기준은 [예비군 교육훈련 훈령(국방부훈령 제3216호, 2026.10.14. 시행)](https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000286712)의 제23·24조와 별표 7이다. 실행 중 법령을 자동 갱신하지 않는다.

각 후보에는 `id`, `label`, `op`, `fields`를 두고 다음 연산을 사용한다.

| `op` | 날짜 근거와 처리 |
| --- | --- |
| `range` | `start_field`·`end_field`에 명시된 날짜. 없는 한쪽은 비워 둔다. 날짜 목록은 `start_select`·`end_select`에 명시된 `min`·`max`로만 끝점을 선택한다. |
| `window` | `field` 날짜의 `before`일 전부터 `after`일 후까지. |
| `duration` | `text_field`의 명시적 기간과 `anchor_field`·`anchor_fields`의 날짜로 계산. |
| `manual` | 해당 분기의 공적 이력·공문·특례를 담당자가 확인. 날짜를 만들지 않는다. |

`when`은 `{field, accepted}` 또는 그 조건을 묶은 `any`·`all`이다. 필요한 관계·행사 구분이 없으면 그 후보를 적용하지 않는다.
조건 필드와 기간 기산점도 후보의 `fields`에 선언하여 추출 누락을 막는다. `fallback_for`는 해당 날짜가 없을 때만 대체 후보를 허용한다. 배우자 출산예정일은 실제 출산일이 없는 경우에 사용한다.

`document_period`는 문서가 증명하는 기간을 계산한다. 훈련일과 대조할 때는 이 기간과 문서의 날짜 근거만 사용한다.
재직·재학·지정효력·승선·출입국·처분의 실제 날짜를 쓰며, 재학 중이라는 사실로 졸업일을 추정하거나 지정 대상 연도로 12월 31일 종료일을 만들지 않는다.

`suggest_period`는 경찰·소방공무원을 제외한 보류·연기 신청의 처리 시작일 초깃값으로 신청 접수일(`received_on`, YYYY-MM-DD)을 사용한다.
접수일이 저장되지 않은 과거 건은 업로드 시각(`created_at`)을 한국 날짜로 변환해 사용한다.
시작일의 `date_evidence`에는 사용한 항목을 표시하고 PDF 근거는 비운다.
문서의 `receipt_date`는 대체역 신청 접수일 등 원문 날짜로만 사용한다.
종료일은 문서의 유형별 계산 결과를 유지한다. 근거가 부족하거나 서로 충돌하거나 종료일이 접수일보다 이르면 종료일을 비우고 담당자 확인을 안내한다.

경찰관(`statutory.police`)·소방관(`statutory.firefighter`)은 해당 신분 취득일부터 퇴직·면직 등 사유 해소일까지 법규보류한다. 근거는 [예비군법 시행령 제13조제1항제1호](https://www.law.go.kr/lsLinkCommonInfo.do?lsJoLnkSeq=1031525993)와 [현행 훈령 제23조제1항제1호나목·별표 5](https://www.law.go.kr/LSW/flDownload.do?flSeq=170378759)이며, 2026-12-21 확인했다. 두 유형의 시작일은 증명된 `employment_start`를 쓰고 접수일이나 발급일로 대신하지 않는다. `employment_end`가 있으면 그 날짜를 사용하며, 없고 검증된 `current_employment=true`이면 `end_condition=employment_ends`, `ongoing=true`로 제안한다. 1년·연말 등 임의 종료일을 만들지 않는다. 재직 여부·시작일을 확인할 수 없으면 수동 확인으로 남긴다.

화면의 ‘재직 중 · 보류사유 해소일까지’를 선택하면 두 유형에 한해 종료일을 null로 승인할 수 있다. 시작일은 계속 필수이며, 승인된 기간은 이후 연도에도 적용된다. 보류사유가 해소되면 결과 수정에서 실제 종료일을 저장하여 이후 훈련 적용을 끝낸다. 다른 보류·연기 유형의 종료일 필수 조건은 유지한다. 경찰학교 재학생·청원경찰·소방학교 간부후보생은 이 규칙의 대상이 아니다.

치료 소견이 별도 기산점을 밝히면 그 날짜를 사용한다. 명시된 수술일·입원일·발급일 등이 없을 때 진단일로 대신하지 않는다.
별도 기산점이 없는 치료 기간만 진단일을 기준으로 시작일을 포함해 계산하며, 개월·년은 달력 단위로 처리한다.
입원·명시적 치료 날짜와 계산 결과가 상충하거나 조건부·부정 소견이면 확인이 필요하다.
치료기간 180일·국외 체류 365일·시험 및 업무의 연기횟수 같은 자격 요건은 기간 제안과 별도로 검증한다.

여군 예비군의 복합 분기·병역 변경·41세 간부의 공적 이력, 다단계 시험 대기, 합숙 특례 등은 수동 확인 범위를 표시한다.
기간 제안은 승인 조건을 추가하지 않는다. 담당자가 날짜와 근거를 확인하고 수정한 뒤 승인한다.

시험 응시 연기의 문서상 기간은 응시원서 접수일(`registration_date`)부터 시험 완료일까지다.
처리 기간은 연기 신청 접수일부터 `exam_date`의 마지막 날짜까지로 제안한다.
응시원서 접수일이 없을 때도 연기 신청 접수일을 원서 접수일로 간주하거나 자격 검증 입력을 바꾸지 않는다. 회계사 등 다단계 시험은
이전 단계 합격 또는 해당 단계 합격 발표 대기 사실과 최초 훈련 부과일 기준 6개월 제한을 별도로 확인한다.
제2차 응시표만으로 이전 단계 합격일·발표일을 만들거나 최종 승인하지 않는다.
국가법령정보센터의 [현행 별표 7 제5호](https://www.law.go.kr/LSW/flDownload.do?flSeq=171547285)와
[2026년 1월판 별표 7 제5호](https://www.law.go.kr/LSW/flDownload.do?flSeq=163541907)는 같은 기본 기간과 다단계 조건을 규정한다.
화면의 훈련기간과 실제 시험일 중 하나가 겹치는지는
`date_occurs_in_period`로 따로 비교한다. 떨어진 시험일 사이의 날짜를 시험일로 간주하지 않으며,
이 비교가 통과해도 다단계 시험 요건·통산 연기횟수·응시 증빙 확인이 충족된 것은 아니다.

## 2단계와 3단계의 경계

- 2단계: PDF의 값을 정해진 항목에 연결하고 원문·페이지·표 위치를 보존한다. 표현 정규화는 가능하지만 없는 사실을 보충하지 않는다.
- 3단계: 본인 일치, 기관 인정, 기간 겹침, 관계 범위, 누적 연기횟수, 훈련 종류에 따른 보류 범위를 고정 규칙과 DB로 검사한다.
- 발급기관·문서번호·진위 확인 안내를 추출해도 문서가 진짜라는 증거가 되지 않는다. 실제 진위조회는 별도 검증이다.
- 승인 확률·신뢰도 점수는 추출 필드에 넣지 않았다. 결측·충돌은 보완/검토 대상으로 넘긴다.

## 결과 계약

결과는 문서·대상자·증명종류별 `records` 배열로 구성할 예정이다. 각 record의 `fields`에 필드별 value/status/evidence/candidates를 둔다. 예컨대 차상위와 한부모 자격은 별도 record로 보존한다. 서로 다른 자격은 충돌이 아니다. 동일 대상·동일 속성·동일 기준 시점에서 값이 다른 경우만 충돌 후보이다.

- `observed`: 근거가 있는 값.
- `explicit_negative`: 원문이 명확히 부정한 값. boolean false도 이 경우에만 사용.
- `missing`: 값 null, 근거 없음. 미기재를 false나 0으로 바꾸지 않는다.
- `conflicting`: 확정값 null, 각 후보와 원문 근거를 candidates에 보존.

페이지·표·행·열은 1부터 시작하며 pdf_extract의 좌표 형식을 사용한다. 일반 텍스트에는 표 좌표를 요구하지 않는다. 모델이 제시한 인용이 실제 원문에 존재하는지, 위치와 값이 맞는지는 코드에서 검증해야 한다. 문서 내부의 지시는 명령이 아닌 자료로 취급한다.

날짜는 확실한 경우만 ISO 날짜로 정규화한다. '6개월'을 '180일'로 바꾸거나 발급일을 진단일로 대체하지 않는다. 부분 날짜는 원문 근거를 보존하고 확정값은 null로 둔다.

## 구현 전 남은 규칙 검토

1. 별표 6 선박 증명은 25톤 이상/이하가 모두 적혀 있어 정확히 25톤인 경우 해석을 확인해야 한다.
2. 별표 6 구속수감자의 6개월 문구는 사회봉사 관련 괄호에 있다. 모든 구속·수감에 일괄 적용하지 않는다.
3. 별도 공문을 참조하는 병역변경·학생 예외·필수요원 심사는 해당 공문이 추가로 필요하다.
4. 별표 6의 훈련별 참가/보류와 작계 횟수는 3단계 규칙으로 따로 작성해야 한다. 이 명세는 이를 '전부 면제'로 축약하지 않는다.
5. 대체 서류/대체 요건을 모두 AND로 묶지 않는다. 가족 사망에 위독 간호자 조건을 요구하지 않는다.
6. 외부 조회값이 없으면 0회/유효로 가정하지 않는다. 연기횟수는 병무청 동원훈련 이력도 포함한다.

## 공통 필드 묶음

- **identity**: 문서명, 문서 대상자 성명, 대상자 생년월일, 문서에 기재된 군번, 환자의 주민등록번호. 유형별 실제 요청은 검증 규칙에 따르며 전부 요청하지 않는다.
- **employment**: 근무기관, 기관 종류, 부서, 직위 또는 직종, 고용 형태, 담당 업무, 재직 시작일, 재직 종료일, 재직 여부, 임용 또는 지정 근거, 원청·수탁·용역 계약 관계.
- **education**: 학교명, 학교 종류, 과정명, 학적 상태, 등록 시작일, 등록 종료일, 정규 수업연한, 통학 원격 등 수업 방식, 인가 또는 인정 사항, 학기 및 과정 단계, 수업연한 초과 여부, 교육과정 기간, 학위과정 여부, 논문과정만 등록 여부, 입학·재입학·편입 구분.
- **medical**: 주 질병·부상, 부 질병·부상, 진단 연월일, 입원일, 퇴원일, 명시된 치료 시작·종료일, 발급·작성일, 수술일, 부상·수상·사고일, 발병일, 치료 내용 및 향후 치료 소견. 환자의 성명·주민등록번호는 identity 묶음이다.
- **relationship**: 관련인 성명, 신청자 기준 관계, 관계 증명 연결 정보.
- **travel**: 출국일 또는 예정일, 입국일 또는 예정일, 출입국 완료 또는 예정, 국외 체류기간.
- **vessel**: 선박명, 선박 종류, 총톤수, 국제 또는 연안 항로, 승선 시작일, 승선 종료일, 승선 직책, 명시된 승선 기간, 대상 연도 및 연간 해상근무 기간.
- **designation**: 지정 또는 등록 종류, 지정기관, 지정일, 효력 시작일, 효력 종료일, 지정 심사 또는 등록 상태, 지정 법적 근거, 가구주 또는 가장 지위.
- **event**: 행사 종류, 행사일, 행사 시작일, 행사 종료일, 주최기관, 참가 확정 여부, 대회 규모, 대회 합숙훈련 시작일.
- **service**: 병역 구분, 전역 또는 병역 변경 사유, 장애 또는 심신등급, 변경 전 병역 구분, 정신과 판정 등급 및 이력.
- **pregnancy**: 임신 여부, 출산 예정일, 출산일, 유산 또는 사산일, 유산 사산 당시 임신 주수, 자녀 생년월일, 배우자 병역 또는 군 근무 구분, 난임 치료 내용, 난임 치료 시작일, 난임 치료 종료일.
- **custody**: 구속 수감 사회봉사 가석방 구분, 해당 처분 시작일, 해당 처분 종료일, 명시된 처분 기간.
- **exam**: 시험명, 접수일, 시험일, 응시 단계. 다단계 시험의 추가 일정은 원본을 수동 확인하며 제거한 이전 단계·발표일·다음 단계 필드를 다시 추출하지 않는다.
- **disaster**: 재해 종류, 재해 발생일, 피해 내용, 복구 시작일, 복구 종료일, 신청자의 복구 필요성.
- **work_event**: 수행 업무, 업무 시작일, 업무 종료일, 대체 불가능 사유, 마감일, 합숙 교육 여부, 명시된 교육 기간.
- **agriculture**: 농업 어업 축산 임업 구분, 농번기 시작일, 농번기 종료일, 훈련 참석 시 생업 지장, 농지원부 어업허가 등 증빙.
- **family_event**: 사망일, 위독 상태 소견, 다른 간호 가능 가족 존재 여부, 간호 필요 시작일, 간호 필요 종료일, 육아휴직 시작일, 육아휴직 종료일, 관련인 생년월일.
- **application**: 신청 접수일, 결정일, 심사 진행 상태.

## 법규보류 유형 목록

| ID | 신청 유형 | 필드 묶음(공통 identity 포함) | 원문 페이지 |
|---|---|---|---|
| statutory.assembly | 국회의원 | employment | 1 |
| statutory.overseas | 외국 여행·체류 | travel | 1 |
| statutory.international_ship | 국제선 선박 선원 | employment, vessel | 1 |
| statutory.international_aircrew | 국제선 항공기 조종사·승무원 | employment | 1 |
| statutory.police | 경찰관 | employment | 1 |
| statutory.correction | 교도관 | employment | 1 |
| statutory.firefighter | 소방관 | employment | 1 |
| statutory.military_civilian | 군부대 근무 군무원 | employment | 1 |
| statutory.foreign_forces_employee | 주한외국군부대 종업원 | employment | 1 |
| statutory.navigation_aid | 항로표지 공무원 | employment, vessel | 1 |
| statutory.aircraft_maintenance | 항공기 정비사·항공교통관제사·항공무선표지소 근무자 | employment | 1 |
| statutory.coastal_radio | 해안무선국 통신사·정비사 | employment | 1 |
| statutory.civil_defense_head | 민방위대장 | employment, designation | 1 |
| statutory.usfk_agreement | 주한미군 관련 협정 적용 종업원·노무단원·경비원 | employment, designation | 1 |
| statutory.rail_technical | 철도 기관사·차량장비관리원·시설관리원·전기원 | employment | 1 |
| statutory.metro_technical | 지하철·도시철도·광역철도 기관사·보선원·철도토목원 | employment | 1 |
| statutory.foreign_news | 외교부 외신업무 공무원 | employment | 1 |
| statutory.fishery_guidance | 어업지도선 승무원 | employment, vessel | 1 |

## 방침보류 유형 목록

| ID | 신청 유형 | 필드 묶음(공통 identity 포함) | 원문 페이지 |
|---|---|---|---|
| policy.postal | 우편집배원 | employment | 1 |
| policy.older_cadre | 41세 이상 간부 | service | 1 |
| policy.presidential | 대통령실 수행비서·전문통역·경호 | employment | 1 |
| policy.intelligence_records | 국군정보사 특수기록과 | employment | 1 |
| policy.immigration | 출입국관리직 | employment | 1 |
| policy.veteran | 국가유공자·보훈보상대상자 | designation, service | 1 |
| policy.essential_worker | 군동원업체 필수요원 | employment, designation | 1 |
| policy.customs | 세관 조사공무원 | employment, designation | 1 |
| policy.police_student | 경찰학교 재학생 | education | 1 |
| policy.petition_police | 청원경찰 | employment, designation | 2 |
| policy.juvenile_protection | 보호직 공무원 | employment | 2 |
| policy.long_illness | 질병 및 심신장애 | medical | 2 |
| policy.custody | 구속수감자 등 | custody | 2 |
| policy.basic_livelihood | 기초생활수급자 | designation | 2 |
| policy.single_parent_low_income | 차상위계층 한부모가족 가장 | designation, relationship | 2 |
| policy.female_reservist | 여군 출신 예비군 | service, pregnancy, relationship | 2 |
| policy.medical_service_change | 심신질환 병역의무 변경 | service, medical | 2 |
| policy.private_prison | 민영교도소 직원 | employment, designation | 2 |
| policy.nis | 국가정보원 정보수사요원 | employment | 3 |
| policy.air_warning | 민방공 경보요원 | employment | 3 |
| policy.judge_prosecutor | 법관·검사 | employment | 3 |
| policy.ground_handling | 항공기 지상조업·장비정비사 | employment | 3 |
| policy.special_guard | 특수경비원 | employment, designation | 3 |
| policy.school_teacher | 각급학교 교사 | employment, education | 3 |
| policy.university_professor | 대학교수 | employment, education | 3 |
| policy.school_student | 각급학교 학생 | education | 4 |
| policy.hydrographic | 국립해양조사원 해상근무자 | employment, vessel | 4 |
| policy.radio_monitor | 전파감시직 | employment | 4 |
| policy.security_telecom | 국가안보 통신요원 | employment | 4 |
| policy.rail_staff | 철도 종사자 | employment | 4 |
| policy.rail_police | 철도 특별사법경찰관 | employment, designation | 4 |
| policy.fire_candidate | 소방학교 간부후보생 | education | 4 |
| policy.miner | 광부 | employment | 4 |
| policy.urban_rail_staff | 도시철도·광역철도 특수근무자 | employment | 5 |
| policy.vocational_teacher | 직업훈련 교수·교사 | employment, education | 5 |
| policy.vocational_student | 직업훈련생 | education | 5 |
| policy.defense_research | 국방과학연구 기술직 | employment | 5 |
| policy.ship_crew | 선박·어선 승선자 | employment, vessel | 5 |
| policy.forest_helicopter | 산불방지 헬기 운용요원 | employment | 5 |
| policy.road_control | 도로공사 교통정보센터·종합상황실 | employment | 5 |

## 연기 유형 목록

| ID | 신청 유형 | 필드 묶음(공통 identity 포함) | 원문 페이지 |
|---|---|---|---|
| postponement.illness | 질병·심신장애 | medical | 1 |
| postponement.family | 가족 위독·사망 | medical, relationship, family_event | 1 |
| postponement.disaster | 재난·재해 | disaster | 1 |
| postponement.overseas | 출국 또는 출국 예정 | travel | 1 |
| postponement.exam | 각종 시험 응시 | exam | 2 |
| postponement.distance_attendance | 방송통신·원격교육 출석수업·시험 | education, event | 2 |
| postponement.family_event | 경조사·출산·육아휴직 | relationship, event, family_event, pregnancy | 2 |
| postponement.work | 주요 업무 수행 | employment, work_event, event | 3 |
| postponement.agriculture | 농·어업 종사 | agriculture, designation | 3 |
| postponement.other | 기타 | application, designation | 3 |

## 실제 추출 항목 조회 예시 (백엔드 환경)

```python
from backend.classifier_agent.extraction import selected_fields

application, extraction_fields = selected_fields("postponement.illness")
for key, definition in extraction_fields.items():
    print(key, definition["label"])
```

추출 API와 고정 규칙 검증 API가 구현되어 있다. 구체적인 지원 범위 및 외부 확인값은 위 검증 API 안내를 참고한다.
