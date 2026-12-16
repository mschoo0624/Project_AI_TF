import { authenticatedFetch } from '../auth/auth'
import { HttpError, jsonRequest, readErrorDetail } from '../../shared/http'

export type CorrectionRecord = {
  id: number; version: number; education_year: number; training_year: number | null
  scheduled_date: string | null; training_type: string; training_round: number
  attendance_status: string; training_hours: number; notes: string | null
  correction_reason_required?: boolean
}
export type CorrectionDraft = {
  idempotency_key: string; correction_reason: string
  entry: {
    education_id: number; expected_version: number; attendance_status: string; training_hours: number
    notes: string; reversal_reason: string | null; override_allowance: boolean; override_reason: string
    input_source: 'manual'
  }
}
type Hours = {
  years: { service_year: number; required_hours: number; recognized_hours: number; remaining_hours: number }[]
  current_hours: { required_hours: number; recognized_hours: number; remaining_hours: number }
  projected_carryover_hours: number; target_year: number
}
export type ResultPreview = {
  preview_token: string; as_of: string; before: Hours; after: Hours; timestamp_note: string
  changes: { label: string; table: string; key: string; before: Record<string, unknown> | null; after: Record<string, unknown> | null }[]
}
export function previewRowIdentity(change: ResultPreview['changes'][number]): string {
  const row = change.after ?? change.before ?? {}
  const year = row.service_year ?? row.education_year ?? row.origin_year
  const round = row.training_round ?? row.origin_round
  return [
    typeof year === 'number' ? `${year}년차` : '',
    typeof row.training_type === 'string' ? row.training_type : '',
    typeof round === 'number' ? `${round}차` : '',
    typeof row.status_key === 'string' ? row.status_key : '',
    typeof row.id === 'number' ? `기록 ${row.id}` : '',
  ].filter(Boolean).join(' · ')
}
export class CorrectionError extends HttpError {
  requestId: string
  constructor(message: string, status: number, requestId: string) {
    super(message, status); this.requestId = requestId
  }
}
export const correctionTitle = (status: number) => status === 401 || status === 403 ? '권한이 없습니다'
  : status === 409 ? '훈련 자료가 변경되었습니다' : status === 422 ? '입력 내용을 확인해 주세요'
    : status === 0 ? '서버에 연결하지 못했습니다' : '훈련 결과를 처리하지 못했습니다'

export function correctionReason(detail: unknown): string {
  if (typeof detail === 'string') {
    const text = detail.replace(/\bapprover\b/gi, '승인 담당자').replace(/\bEducation\b/gi, '훈련')
    return /[가-힣]/.test(text) && !/[a-zA-Z{}<>]/.test(text) ? text : ''
  }
  if (Array.isArray(detail)) return detail.map(correctionReason).filter(Boolean).join(' ')
  if (detail && typeof detail === 'object') {
    if ('errors' in detail) return correctionReason(detail.errors)
    if ('message' in detail) return correctionReason(detail.message)
  }
  return ''
}

export function initialCorrection(record: CorrectionRecord): CorrectionDraft {
  const status = ({ completed: '이수', attended: '참석', unexcused_absence: '무단불참',
    postponed: '연기', round_hold: '보류', 무단_불참: '무단불참' } as Record<string, string>)[record.attendance_status]
    ?? record.attendance_status
  return {
    idempotency_key: crypto.randomUUID(), correction_reason: '',
    entry: { education_id: record.id, expected_version: record.version,
      attendance_status: status, training_hours: record.training_hours, notes: record.notes ?? '',
      reversal_reason: null, override_allowance: false, override_reason: '', input_source: 'manual' },
  }
}

export async function correctionRequest<T>(person: string, action: 'preview' | 'confirm', draft: CorrectionDraft, token?: string): Promise<T> {
  const requestId = crypto.randomUUID().replaceAll('-', '')
  let response: Response
  try {
    response = await authenticatedFetch(
      `${import.meta.env.VITE_API_BASE_URL ?? '/api'}/reservists/training-results/people/${encodeURIComponent(person)}/${action}`,
      { ...jsonRequest('POST', { ...draft, preview_token: token }), headers: { 'Content-Type': 'application/json', 'X-Request-ID': requestId } },
      { preserveSessionOnUnauthorized: true },
    )
  } catch {
    throw new CorrectionError('연결이 끊겨 처리 결과를 확인하지 못했습니다. 입력은 유지됩니다. 연결을 확인하고 다시 시도해 주세요.', 0, requestId)
  }
  if (!response.ok) {
    throw new CorrectionError(correctionReason(await readErrorDetail(response))
      || (response.status === 401 || response.status === 403 ? '로그인 상태와 훈련 결과 정정 권한을 확인해 주세요.'
        : response.status === 409 ? '화면을 연 뒤 자료가 바뀌었습니다. 입력을 유지한 채 최신 기록을 확인해 주세요.'
          : response.status === 422 ? '결과, 인정시간과 필수 사유를 확인해 주세요.'
            : '서버 처리 중 문제가 발생했습니다. 잠시 후 다시 시도해 주세요.'),
    response.status, response.headers.get('X-Request-ID') ?? requestId)
  }
  try { return await response.json() as T }
  catch { throw new CorrectionError('서버 응답을 확인하지 못했습니다. 같은 요청으로 다시 확인해 주세요.', 502, requestId) }
}
