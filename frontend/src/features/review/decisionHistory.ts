import type { DecisionHistory, DecisionSnapshot, ReviewItem } from './classifierApi'

export const decisionLabels: Record<DecisionSnapshot['status'], string> = {
  pending: '검토 대기', approved: '승인', declined: '반려', revoked: '승인 취소',
}
export const decisionActionLabels: Record<DecisionHistory['action'], string> = {
  initial: '최초 처리', correction: '결과 수정', revocation: '승인 취소',
}

type HistoryRow = { label: string; before: string; after: string }
export function decisionHistoryRows(entry: DecisionHistory, reviewItems: ReviewItem[], applicationType = ''): HistoryRow[] {
  const checkNames = new Map(reviewItems.map(item => [item.id, item.label]))
  const checks = (snapshot: DecisionSnapshot) => Object.entries(snapshot.review_checks)
    .filter(([, checked]) => checked).map(([id]) => checkNames.get(id) ?? id).sort().join(', ') || '없음'
  const values = (snapshot: DecisionSnapshot): Record<string, string> => ({
    '처리 결과': decisionLabels[snapshot.status],
    '비고': snapshot.note || '—',
    '적용 시작일': snapshot.scope?.start_date ?? '—',
    '적용 종료일': snapshot.scope?.end_date ?? (snapshot.scope?.start_date
      && ['statutory.police', 'statutory.firefighter'].includes(applicationType) ? '보류사유 해소일까지' : '—'),
    '대상 훈련': snapshot.scope?.education_record_id == null ? snapshot.scope ? '기간 내 전체 훈련' : '—' : `기록 #${snapshot.scope.education_record_id}`,
    '훈련 연도': snapshot.scope?.training_year == null ? '—' : `${snapshot.scope.training_year}년`,
    '확인 항목': checks(snapshot),
  })
  const before = entry.action !== 'initial' && entry.before ? values(entry.before) : null
  const after = values(entry.after)
  return Object.entries(after).filter(([label, value]) => before ? before[label] !== value : value !== '—')
    .map(([label, value]) => ({ label, before: before?.[label] ?? '—', after: value }))
}
