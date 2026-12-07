# 화면 데이터 조회·집계

인원별 원본 양식 PDF 출력 API는 [예비군 편성카드](../formation_card/README.md)를 참고하세요.

인원 기본정보에는 소집부대(`callup_unit`), 집결일시(`assembly_time`), 응소시간(`response_time`), 주소(`address`)를 선택 항목으로 저장합니다. 집결일시와 응소시간은 `M+1일 14시`, `6H 이내` 같은 문구를 그대로 보존하는 문자열입니다. 미입력·공백 입력은 `NULL`로 저장하며 기존 인원에게 기본값을 채우지 않습니다. 소집부대·집결일시·응소시간은 100자, 주소는 255자까지 입력할 수 있습니다. 주특기는 기존 `specialty`, 동원구분은 기존 `mobilization_status`를 사용합니다.

이 항목들은 인원 생성·조회·수정과 전입 자료에 함께 전달되며, 대상자 상세 정보에서 수정할 수 있습니다. 서버 시작 시 기존 DB에 없는 열만 추가합니다. 항목을 생략한 수정 요청은 기존 값을 유지하고, 빈칸으로 제출하면 값을 지웁니다.

대시보드·훈련 진행도·훈련 명단은 필요한 인원의 훈련 이력, 연차별 상태, 승인된 보류·연기와 이월 결과를 묶어서 읽고 한 번의 계산 안에서 재사용합니다. 훈련 미이수 검토 목록과 편제 집계도 인원·하위 단위마다 반복 조회하거나 합산하지 않습니다. 요청 간 계산 결과를 저장하지 않으므로 다음 조회는 현재 DB를 반영합니다.

관련 코드는 [훈련 계산](training.py), [대시보드 집계](dashboard.py), [편제 집계](organization.py), [인원·검토 목록 API](../api/reservists.py)에 있습니다.

조회 동등성·수정 후 갱신·조회 횟수 검사는 프로젝트의 `backend` 폴더에서 실행합니다.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_training_query_reuse.py tests/test_training_list_queries.py tests/test_page_query_reuse.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_person_additional_fields.py -q
```
