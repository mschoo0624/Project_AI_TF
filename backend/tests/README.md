# 자동 테스트

프로젝트 루트에서 전체 Python 테스트를 실행합니다.

```powershell
.\backend\.venv\Scripts\python.exe -m pytest -q
```

루트 `pytest.ini`는 업무 API·서비스, 문서 추출·검증, 평가 점수 계산, 법령 전처리·인덱스, 데스크톱 패키징·오프라인 자산 검증 테스트를 수집합니다. DB를 사용하는 테스트는 메모리 또는 임시 SQLite를 사용하며 실제 인원 DB와 제출 기록을 변경하지 않습니다. 모델 호출은 테스트 대역으로 검증하므로 Ollama 실행이나 모델 다운로드가 필요하지 않습니다.

`conftest.py`는 업무·분류기 테스트에서 실제 HTTP 요청을 차단하고, 통합 DB를 기본으로 사용하는 업무일지·서류 제출 저장소를 테스트별 임시 SQLite로 분리합니다. 새 테스트도 외부 서버 대신 모의 응답 또는 프로세스 내부 `TestClient`를 사용해야 합니다.

`backend`에서 특정 업무 테스트만 실행할 수도 있습니다.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_person_additional_fields.py -q
```

프론트엔드와 데스크톱 HTTP 게이트웨이는 각각 별도로 확인합니다.

```powershell
npm --prefix frontend test
npm --prefix frontend run lint
npm --prefix frontend run build
npm --prefix desktop test
```

실제 PDF를 언어 모델로 처리하는 평가 스크립트는 위 자동 테스트에 포함하지 않습니다. 실행 방법과 입력·출력은 [분류기 평가 문서](../classifier_agent/evaluation/README.md)를 참고하세요.
