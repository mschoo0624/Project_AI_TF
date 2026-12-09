const PERSON_STATUS_LABELS: Record<string, string> = {
  active: '활성', on_leave: '휴가 중', inactive: '비활성', overseas: '국외 체류', 보류: '보류',
}

export const personStatusLabel = (status: string) => PERSON_STATUS_LABELS[status] ?? status

const OPERATIONAL_STATUS_LABELS: Record<string, string> = {
  '편성 가능': '편성 대상', '고발대상자': '고발 검토 대상',
}

export const operationalStatusLabel = (status: string) => OPERATIONAL_STATUS_LABELS[status] ?? status

export const operationalStatusOptions = [
  '편성 가능', '편성 완료', '보류', '연기', '고발대상자', '학생예비군', '동원미지정',
  '0년차', '7년차 이상', '비활성', '휴가 중', '국외 체류', '연차 미등록', '연차 확인 필요',
  '직책 미등록', '동원 상태 확인 필요', '등록 상태 확인 필요', '편성 확인 필요',
  '상태 확인 필요',
]

export const operationalStatusKeys = (statuses: readonly string[] | undefined) =>
  statuses?.length ? statuses : ['상태 확인 필요']

export const operationalStatusLabels = (statuses: readonly string[] | undefined) =>
  operationalStatusKeys(statuses).map(operationalStatusLabel)

export type FormationFillResult = {
  total_assigned: number
  total_shortfall: number
  eligible_candidates: number
  excluded_candidates: number
  remaining_eligible: number
  excluded_by_reason: Record<string, number>
  unplaced_by_reason: Record<string, number>
}

export function automaticAssignmentSummary(result: FormationFillResult): string {
  const counts = [result.total_assigned, result.total_shortfall, result.eligible_candidates,
    result.excluded_candidates, result.remaining_eligible]
  const validReasonCounts = (reasons: Record<string, number>) =>
    !!reasons && typeof reasons === 'object'
    && Object.values(reasons).every(value => Number.isInteger(value) && value >= 0)
  const reasonCount = (reasons: Record<string, number>) =>
    Object.values(reasons).reduce((total, value) => total + value, 0)
  if (!counts.every(value => Number.isInteger(value) && value >= 0)
    || result.remaining_eligible + result.total_assigned !== result.eligible_candidates
    || !validReasonCounts(result.excluded_by_reason)
    || !validReasonCounts(result.unplaced_by_reason)
    || reasonCount(result.excluded_by_reason) !== result.excluded_candidates
    || reasonCount(result.unplaced_by_reason) !== result.remaining_eligible) {
    throw new Error('자동편성 집계 응답을 확인할 수 없습니다. 백엔드 재시작 후 다시 조회하세요.')
  }
  const formatReasons = (reasons: Record<string, number>) => Object.entries(reasons)
    .filter(([, count]) => count > 0)
    .sort(([left], [right]) => left.localeCompare(right, 'ko'))
    .map(([reason, count]) => `${reason} ${count}명`)
    .join(', ') || '없음'
  return `${result.total_assigned}명 새로 편성 · 빈자리 ${result.total_shortfall}개 · 미편성 대상 ${result.remaining_eligible}명 · 제외 ${result.excluded_candidates}명 · 제외 사유: ${formatReasons(result.excluded_by_reason)} · 미편성 사유: ${formatReasons(result.unplaced_by_reason)}`
}

export function confirmProsecutionReview(
  flagged: boolean, name: string, confirm: (message: string) => boolean = message => window.confirm(message),
) {
  return !flagged || confirm(`${name}: 고발 검토 대상 경고가 있습니다. 검토용 표시이며 편성 자격·우선순위에는 영향을 주지 않습니다. 편성을 진행하시겠습니까?`)
}

async function readReviewWarning(response: Response): Promise<boolean> {
  if (!response.ok) throw new Error(`고발 검토 경고를 확인하지 못했습니다. (HTTP ${response.status})`)
  const data: unknown = await response.json()
  if (!data || typeof data !== 'object' || !('flagged' in data) || typeof data.flagged !== 'boolean') {
    throw new Error('고발 검토 경고 응답을 확인할 수 없습니다.')
  }
  return data.flagged
}

export async function assignmentReviewWarning(apiBase: string, personIds: readonly string[]) {
  return readReviewWarning(await fetch(`${apiBase}/squads/assignments/review-warning`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(personIds),
  }))
}

export async function transferReviewWarning(apiBase: string, transferId: number) {
  return readReviewWarning(await fetch(`${apiBase}/transfers/${transferId}/assignment-review-warning`))
}
