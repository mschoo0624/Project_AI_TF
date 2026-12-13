# 대시보드

대시보드 화면과 그래프는 `src/App.tsx`에서 조합합니다. 인원·일일업무 집계와 병력·훈련 예측은 `/dashboard` API를 사용합니다. 인원 상세 수정은 자원관리 화면에서 수행합니다.

이 폴더의 역할은 다음과 같습니다.

- `dashboardLayout.ts`, `useDashboardConfig.ts`: 위젯 배치·크기·표시 설정
- `scheduleStore.ts`, `useSchedules.ts`: 개인 일정
- `todoStore.ts`, `useTodos.ts`: 개인 할 일
- `scheduleColors.ts`: 일정의 색상과 이름

배치·개인 일정·할 일은 계정 이름별로 브라우저 `localStorage`에 보관합니다. 부대 일정과 교육훈련 일정은 `features/unit`의 API 조회 결과를 달력에 함께 표시합니다. 연락 알림은 메시지 시연 상태를 사용하며 서버의 업무 통계와는 별개입니다.

데이터 집계와 검증은 [백엔드 서비스 문서](../../../../backend/user/app/services/README.md), 화면 실행·검사는 [프론트엔드 안내](../../../README.md)를 참고하세요.
