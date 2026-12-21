import { apiBase, authenticatedFetch } from '../auth/auth'

export type AssignmentSchedule = {
  id: number; title: string; training_type: string; training_round: number; service_year: number
  status: string; version: number
  sessions: { session_date: string }[]
}
export type AssignmentPerson = {
  military_number: string; name: string; branch: string; rank: string | null
  service_year: number | null; specialty: string | null; personnel_category: string
  registration_status: string; training_round: number | null
  assignment_state: 'assignable' | 'assigned' | 'unavailable'; assignment_reason: string | null
  hours_state: 'remaining' | 'completed' | 'excess' | 'needs_review'; hours_label: string
  warnings: string[]
}
export type AssignmentData = {
  people: AssignmentPerson[]
  counts: Record<'all' | 'assignable' | 'assigned' | 'unavailable', number>
  unavailable_by_reason: Record<string, number>
  as_of: string
  schedule: AssignmentSchedule
}
export type AssignmentIssue = { person_id: string; reason: string }
export type AssignmentFailure = {
  kind: 'validation' | 'stale' | 'permission' | 'network' | 'server' | 'outcome'
  title: string; message: string; next: string; requestId: string; issues: AssignmentIssue[]
  assigned?: string[]
}

const REASONS: Record<string, string> = {
  'Person is already on this roster': '이미 이 일정에 부과됨',
  'Reservist not found': '인원 정보가 삭제되었거나 변경되었습니다.',
  'Training schedule not found': '선택한 훈련일정을 찾을 수 없습니다.',
  'Service year is in the future': '아직 해당 연차의 훈련을 부과할 수 없습니다.',
  'Service year has no training plan': '해당 연차의 훈련 계획이 없습니다.',
  'Service year has no training requirement': '해당 연차에 부과할 훈련 의무가 없습니다.',
  'Roster contains duplicate military numbers': '같은 군번이 중복 선택되었습니다.',
  'Schedule has no sessions': '훈련일정에 세션이 없습니다.',
  'Schedule is not open for roster assignment': '현재 부과할 수 있는 상태의 일정이 아닙니다.',
  'Roster can only be changed for scheduled events': '예정 상태의 일정에만 훈련을 부과할 수 있습니다.',
  'Roster is locked for this demo result entry': '시연 결과 입력으로 인해 명단이 잠겨 있습니다.',
  'The roster is locked for this demo result entry': '시연 결과 입력으로 인해 명단이 잠겨 있습니다.',
  'Scheduler or approver role required': '담당자 또는 승인자 권한이 필요합니다.',
}

export function assignmentReason(value: unknown): string {
  if (typeof value !== 'string') return '입력 내용 또는 인원 정보를 확인해 주세요.'
  if (REASONS[value]) return REASONS[value]
  if (/[가-힣]/.test(value) && !/traceback|exception|sqlalchemy|\berror\b|<\/?|[{]/i.test(value)) return value
  return '처리 조건을 확인할 수 없습니다. 목록을 새로고침한 뒤 다시 확인해 주세요.'
}

export function warningLabel(code: string): string {
  const labels: Record<string, string> = {
    unfinished_sessions: '올해 아직 끝나지 않은 훈련이 있습니다.',
    missing_results: '올해 입력되지 않은 훈련 결과가 있습니다.',
    stored_vs_projected_mismatch: '저장 이월과 예상 이월이 다릅니다.',
    carryover_expiry_policy_not_defined: '이월 소멸 기준을 확인해야 합니다.',
    service_year_mismatch: '저장 연차와 날짜 기준 연차가 다릅니다.',
    missing_service_year: '연차가 등록되지 않았습니다.',
    missing_discharge_date: '전역일을 확인해야 합니다.',
    student_semester_data_missing: '학생 학기 정보를 확인해야 합니다.',
    missing_designated_status: '동원 구분을 확인해야 합니다.',
  }
  return labels[code] ?? '훈련 계산 근거를 확인해야 합니다.'
}

export function assignableSelection(data: AssignmentData, selection: ReadonlySet<string>): Set<string> {
  return new Set(data.people.filter(row =>
    row.assignment_state === 'assignable' && selection.has(row.military_number),
  ).map(row => row.military_number))
}

export function selectionIssues(data: AssignmentData, selection: ReadonlySet<string>): AssignmentIssue[] {
  const people = new Map(data.people.map(row => [row.military_number, row]))
  return [...selection].flatMap(id => {
    const row = people.get(id)
    return row?.assignment_state === 'assignable' ? [] : [{
      person_id: id, reason: assignmentReason(row?.assignment_reason ?? '인원 정보가 변경되었거나 목록에서 제외되었습니다.'),
    }]
  })
}

export function validationFailure(issues: AssignmentIssue[], requestId = ''): AssignmentFailure {
  return {
    kind: 'validation', title: '부과할 수 없는 인원이 있습니다',
    message: '선택한 인원의 현재 부과 조건을 확인했습니다.',
    next: '사유를 확인하고, 가능한 인원만 남겨 다시 검토해 주세요.', issues, requestId,
  }
}

export class AssignmentRequestError extends Error {
  failure: AssignmentFailure
  constructor(failure: AssignmentFailure) { super(failure.message); this.failure = failure }
}

export async function assignmentCandidates(path: string, init: RequestInit = {}): Promise<AssignmentData> {
  const data = await assignmentRequest<AssignmentData>(`${path}/assignment-candidates`, init)
  if (!data || !Array.isArray(data.people) || !data.schedule || !Array.isArray(data.schedule.sessions)
    || !data.counts || !Object.values(data.counts).every(value => Number.isInteger(value) && value >= 0)
    || !data.people.every(row => ['assignable', 'assigned', 'unavailable'].includes(row.assignment_state)
      && typeof row.hours_label === 'string' && Array.isArray(row.warnings))) {
    throw new AssignmentRequestError({
      kind: 'server', title: '목록 응답을 확인하지 못했습니다',
      message: '부과 대상자 응답에 필요한 표시 정보가 없습니다.',
      next: '백엔드 업데이트 및 재시작 여부를 확인한 뒤 다시 시도해 주세요.', requestId: '', issues: [],
    })
  }
  return data
}

export async function assignmentRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const requestId = crypto.randomUUID().replaceAll('-', '')
  const headers = new Headers(init.headers)
  headers.set('X-Request-ID', requestId)
  let response: Response
  try {
    response = await authenticatedFetch(`${apiBase()}${path}`, { ...init, headers }, { preserveSessionOnUnauthorized: true })
  } catch (error) {
    if (init.signal?.aborted) throw error
    throw new AssignmentRequestError({
      kind: 'network', title: '서버에 연결하지 못했습니다',
      message: '연결이 끊겨 요청 결과를 확인할 수 없습니다.',
      next: '연결을 확인한 뒤 다시 시도해 주세요. 부과 요청은 명단부터 확인하며 자동으로 재전송하지 않습니다.',
      requestId, issues: [],
    })
  }
  if (response.ok) return response.json() as Promise<T>
  let detail: unknown
  try { detail = (await response.json() as { detail?: unknown }).detail }
  catch { detail = null }
  const base = { requestId: response.headers.get('X-Request-ID') ?? requestId, issues: [] }
  let failure: AssignmentFailure
  if (response.status === 401 || response.status === 403) {
    failure = { ...base, kind: 'permission', title: '권한이 없습니다',
      message: '훈련부과 요청을 처리할 권한을 확인하지 못했습니다.', next: '로그인 상태와 담당자 권한을 확인해 주세요.' }
  } else if (response.status === 409) {
    failure = { ...base, kind: 'stale', title: '목록이 변경되었습니다',
      message: assignmentReason(detail), next: '새로고침하면 현재 부과 가능한 선택만 유지합니다.' }
  } else if (response.status === 422) {
    const errors = detail && typeof detail === 'object' && 'errors' in detail && Array.isArray(detail.errors)
      ? detail.errors : []
    const issues = errors.flatMap((row: unknown) =>
      row && typeof row === 'object' && 'person_id' in row && typeof row.person_id === 'string'
        ? [{ person_id: row.person_id, reason: assignmentReason('error' in row ? row.error : null) }] : [])
    failure = validationFailure(issues, base.requestId)
    if (!issues.length) failure.message = assignmentReason(detail)
  } else {
    failure = { ...base, kind: 'server', title: '요청을 처리하지 못했습니다',
      message: response.status === 404 ? '선택한 일정이나 인원 정보를 찾을 수 없습니다.' : '서버 처리 중 문제가 발생했습니다.',
      next: '잠시 후 다시 시도해 주세요. 부과 요청은 현재 명단을 확인한 뒤 다시 검토합니다.' }
  }
  throw new AssignmentRequestError(failure)
}
