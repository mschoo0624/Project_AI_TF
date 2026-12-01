# 화면 데이터 조회·집계

대시보드·훈련 진행도·훈련 명단은 필요한 인원의 훈련 이력, 연차별 상태, 승인된 보류·연기와 이월 결과를 묶어서 읽고 한 번의 계산 안에서 재사용합니다. 훈련 미이수 검토 목록과 편제 집계도 인원·하위 단위마다 반복 조회하거나 합산하지 않습니다. 요청 간 계산 결과를 저장하지 않으므로 다음 조회는 현재 DB를 반영합니다.

관련 코드는 [훈련 계산](training.py), [대시보드 집계](dashboard.py), [편제 집계](organization.py), [인원·검토 목록 API](../api/reservists.py)에 있습니다.

조회 동등성·수정 후 갱신·조회 횟수 검사는 프로젝트의 `backend` 폴더에서 실행합니다.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_training_query_reuse.py tests/test_training_list_queries.py tests/test_page_query_reuse.py -q
```
