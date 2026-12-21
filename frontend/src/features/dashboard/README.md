# 홈 화면

홈 화면과 그래프는 `src/App.tsx`에서 조합합니다. 대상자 구성은 `/dashboard/summary`에서 가져오고, 최근 접속 시각은 `/auth/me`의 계정별 최신 로그인 기록을 한국 시간으로 표시합니다. **사용자 구성**에서 위젯을 편집할 수 있습니다.

날짜별 인원 현황은 `DailyPanel.tsx`에서 `/dashboard/daily?day=YYYY-MM-DD`를 조회합니다. 한국 날짜 기준으로 항목마다 같은 군번을 한 번만 셉니다. 기록이 없으면 0, 조회 중이거나 실패하면 —로 표시합니다.

| 항목 | 집계 기준 |
| --- | --- |
| 출국자·귀국자 | 일반 국외 체류 기록의 출국일·실제 귀국일. 귀국 예정일과 선원·승무원 근무 기간 제외 |
| 전입자 | 전입 승인일 또는 명부에서 ‘예비군 전입’으로 직접 등록한 업무의 발생일 |
| 전출자 | 업무일지에 전출 확정으로 기록된 인원. 현재 별도의 전출 처리 화면은 없으며 인원 삭제는 제외 |

훈련 위젯은 `TrainingPanels.tsx`에 있습니다. **훈련 이수 현황**은 `/dashboard/summary`의 현재 연차 대상·완료·미응소 인원을, **훈련 결과 처리**는 `/reservists/training-results/worklists`의 항목별 건수를 보여줍니다. 0건인 항목은 숨기고, 누르면 훈련결과 화면을 엽니다.

이 폴더의 역할은 다음과 같습니다.

- `dashboardLayout.ts`, `useDashboardConfig.ts`: 위젯 배치·크기·표시 설정
- `scheduleStore.ts`, `useSchedules.ts`: 개인 일정
- `todoStore.ts`, `useTodos.ts`: 개인 할 일
- `scheduleColors.ts`: 일정의 색상과 이름

배치·개인 일정·할 일은 계정 이름별로 브라우저 `localStorage`에 보관합니다. 부대 일정과 교육훈련 일정은 `features/unit`의 API 조회 결과를 달력에 함께 표시합니다. 연락 알림은 메시지 시연 상태를 사용하며 서버의 업무 통계와는 별개입니다.

데이터 집계와 검증은 [백엔드 서비스 문서](../../../../backend/user/app/services/README.md), 화면 실행·검사는 [프론트엔드 안내](../../../README.md)를 참고하세요.
